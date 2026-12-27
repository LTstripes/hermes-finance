"""Synthetic evidence enrichment of an existing SOURCE; no reimport."""

import json
from copy import deepcopy
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_statement_import_mybroker import FILENAME
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import (
    _broker_month_apply,
    _broker_month_preview,
    _broker_month_setup,
    draft_structure_xml,
)

from hermes_finance.main import create_app


def typed_bond_intake_xml(*, sell=False, copies=1):
    root = ET.fromstring(draft_structure_xml())
    table = root.find("{MyBroker}Trades/{MyBroker}Report/{MyBroker}Tablix2")
    table.set("Textbox118", "⁸ В случае сделки по облигации, сумма включает НКД.")
    table.set("Textbox73", "\r\nКомиссия\r\nбанка")
    table.set("Textbox64", "Сумма сделки \r\nв валюте расчетов⁸")
    trades = table.find("{MyBroker}Details_Collection")
    template = deepcopy(trades[0])
    trades.clear()
    rows = root.find(".//{MyBroker}Trades2//{MyBroker}rn_Collection")
    money_template = deepcopy(rows[0])
    rows.clear()
    direction = 1 if sell else -1
    for i in range(copies):
        trade = deepcopy(template)
        native = str(10000000001 + i)
        trade.set("trade_no", native + "\r\n" + str(2000000001 + i))
        trade.set("p_name", "Synthetic bond")
        trade.set("qty", "-2" if sell else "2")
        trade.set("summ_nkd", "3.50")
        trade.set("bank_tax", "2.45")
        trades.append(trade)
        for operation, description, amount in (
            ("Расчеты по сделке " + native, "Synthetic principal", str(direction * 996.50)),
            ("НКД по сделке", "c Synthetic bond", str(direction * 3.50)),
            ("Комиссия по сделке " + native, "Synthetic fee", "-2.45"),
        ):
            row = deepcopy(money_template)
            row.find("{MyBroker}oper_type").set("oper_type", operation)
            row.find(".//{MyBroker}comment").set("comment", description)
            row.find(".//{MyBroker}p_code[@volume]").set("volume", amount)
            rows.append(row)
    for row in list(rows)[:-1]:
        for tag, key in (
            ("Textbox83", "money_volume"),
            ("Textbox84", "all_volume"),
            ("Textbox93", "debet_volume"),
        ):
            row.find(".//{MyBroker}" + tag).set(key, "")
    security = root.find(".//{MyBroker}Details[@ISIN1]")
    security.set("active_type", "Облигации")
    security.set("active_name", "Synthetic bond")
    security.set("income_rest", str(10 + (2 * copies if sell else -2 * copies)))
    cash = root.find(".//{MyBroker}Details[@active_name='RUB']")
    opening = Decimal(400 if sell else 400 + copies * 1000)
    closing = opening + copies * (direction * Decimal(1000) - Decimal("2.45"))
    cash.set("income_rest", str(opening))
    cash.set("real_rest", str(closing))
    return ET.tostring(root)


@pytest.mark.parametrize("sell,copies", [(False, 1), (False, 2), (True, 1), (True, 2)])
def test_typed_bond_basis_preserves_complete_equivalent_sets(sell, copies):
    from hermes_finance.statement_import.broker_intake_evidence import read_intake_evidence

    evidence = read_intake_evidence(typed_bond_intake_xml(sell=sell, copies=copies), FILENAME)
    assert evidence["issues"] == []
    assert len(evidence["nkd_cohorts"]) == 1
    cohort = evidence["nkd_cohorts"][0]
    assert len(cohort["occurrences"]) == len(cohort["trade_identities"]) == copies
    assert cohort["signed_nkd_minor"] == (350 if sell else -350)
    assert all("trade_identity" not in row for row in cohort["occurrences"])


@pytest.mark.parametrize("mutation", ["missing_caption", "extra_nkd", "hidden_identity"])
def test_typed_source_evidence_never_guesses_missing_basis_or_occurrences(mutation):
    from hermes_finance.statement_import.broker_intake_evidence import read_intake_evidence

    root = ET.fromstring(typed_bond_intake_xml(copies=2))
    if mutation == "missing_caption":
        root.find("{MyBroker}Trades/{MyBroker}Report/{MyBroker}Tablix2").set(
            "Textbox118", "Unknown"
        )
    elif mutation == "extra_nkd":
        rows = root.find(".//{MyBroker}Trades2//{MyBroker}rn_Collection")
        rows.insert(0, deepcopy(rows[1]))
    else:
        root.find(".//{MyBroker}Details1").set("acc_code", "hidden")
    evidence = read_intake_evidence(ET.tostring(root), FILENAME)
    assert evidence["issues"]


@pytest.mark.parametrize("sell,copies", [(False, 1), (False, 2), (True, 2)])
def test_typed_statement_money_reuses_trade_writer_and_complete_group_readback(
    database, sell, copies
):
    from test_statement_import_mybroker import ACCOUNT
    from test_statement_import_mybroker_endpoints import _all_month_tables

    from hermes_finance.domain.clean_instrument_return import trade_amount_with_nkd
    from hermes_finance.persistence import BrokerMonthApply, Instrument
    from hermes_finance.services import broker_money
    from hermes_finance.services.broker_statement_money import plan_statement_money
    from hermes_finance.services.source_cash_coverage import PAID_NKD_CONTRACT, inventory
    from hermes_finance.services.source_instrument_returns import read_instrument_returns
    from hermes_finance.services.source_intake import save_intake

    intent = _broker_month_setup(database)
    with database.session_factory() as session:
        session.get(Instrument, 1).instrument_type = "bond"
        session.commit()
    client = TestClient(create_app(database=database))
    raw = typed_bond_intake_xml(sell=sell, copies=copies)
    requested = intent
    preview = _broker_month_preview(client, requested, raw)
    assert preview["can_apply"], preview["conflicts"]
    response = _broker_month_apply(client, requested, preview, raw)
    assert response.status_code == 200, response.text
    with database.session_factory() as session:
        base = session.get(BrokerMonthApply, "synthetic-batch")
        money_intent, plan = plan_statement_money(session, base, (FILENAME, raw), payouts=[])
        broker_money.stage_money(
            session,
            money_intent,
            plan,
            base,
            request_id="typed-money",
            fingerprint="a" * 64,
            confirmation_digest=plan["confirmation_digest"],
        )
        session.commit()
        result = broker_money.read_money(session, "typed-money")
        assert not any(
            r in result["exceptions"]
            for r in [
                "commission_basis_unresolved",
                "settlement_principal_unresolved",
                "money_semantics_unsupported",
            ]
        ), result["exceptions"]
        assert len(result["targets"]) == copies
        proof = result["accepted"]
        assert len(proof["statement_groups"][0]["occurrences"]) == copies
        assert all(r["role"] == "trade" for r in proof["occurrences"])
        # Only v5 can classify a cohort. V4 still requires individual ownership.
        interval = (base.account_id, date(2029, 12, 31), date(2030, 1, 31))
        legacy = inventory(session, *interval, contract=PAID_NKD_CONTRACT)
        assert all(t["blockers"] for t in legacy["paid_nkd_authority"]["targets"])
        assert sum(m["disposition"] == "unresolved" for m in legacy["money_dispositions"]) == copies
        inv = inventory(session, *interval)
        authority = inv["paid_nkd_authority"]
        assert "paid_nkd_money_journal_invalid" not in inv["blockers"]
        assert len(authority["targets"]) == copies
        assert [r["request_id"] for r in authority["raw_journal"]] == ["typed-money"]
        assert all(not t["blockers"] for t in authority["targets"])
        assert "money_disposition_unresolved" not in inv["blockers"]
        group = proof["statement_groups"][0]
        grouped = [
            m
            for m in inv["money_dispositions"]
            if m["disposition"] == "accepted_non_owner_grouped_nkd"
        ]
        assert len(grouped) == copies
        assert all(
            m["authority"]["target"] == group["group_id"] and "trade_target_id" not in m
            for m in grouped
        )
        assert all(
            t["cash_proof"]["nkd_leg"]["direction"] == ("credit" if sell else "debit")
            for t in proof["targets"]
        )
        assert all(
            r["ordinal"] not in {o["ordinal"] for o in proof["statement_groups"][0]["occurrences"]}
            for r in proof["occurrences"]
        )

    with database.session_factory() as session:
        save_intake(session, document=raw, filename=FILENAME, request_id="fee-original")
    before = _all_month_tables(database)
    with database.session_factory() as session:
        report = read_instrument_returns(
            session, source_account=ACCOUNT, clean_projection=True, include_monthly_history=False
        )
    executions = [
        e for row in report.instruments for e in row.analysis.events if e.kind in {"BUY", "SELL"}
    ]
    assert len(executions) == copies
    for event in executions:
        assert event.kind == ("SELL" if sell else "BUY")
        assert event.counted, event.reason_codes
        (commission,) = [leg for leg in event.cash_legs if leg.role == "commission"]
        assert commission.ownership.startswith("money:")
        assert commission.account_cash_kopecks == -245
        if not sell:
            assert sum(leg.account_cash_kopecks for leg in event.cash_legs) == -100245
        else:
            # A sale cohort proves total accrued interest without assigning
            # its anonymous cash rows to individual trades.
            assert event.attribution_basis == "analytical_sale_nkd_group"
        assert trade_amount_with_nkd(event) == 100000
    assert _all_month_tables(database) == before


def add_synthetic_posting(raw, operation, narrative, amount, day="2030-01-20"):
    root = ET.fromstring(raw)
    collection = root.find(".//{MyBroker}Trades2//{MyBroker}settlement_date_Collection")
    group = deepcopy(collection[0])
    group.set("settlement_date", day + "T00:00:00")
    rows = group.find("{MyBroker}rn_Collection")
    row = deepcopy(rows[-1])
    rows.clear()
    row.set("last_update", day + "T15:00:00")
    row.find("{MyBroker}oper_type").set("oper_type", operation)
    row.find(".//{MyBroker}comment").set("comment", narrative)
    row.find(".//{MyBroker}p_code[@volume]").set("volume", amount)
    rows.append(row)
    collection.append(group)
    cash = root.find(".//{MyBroker}Details[@active_name='RUB']")
    cash.set("real_rest", str(Decimal(cash.get("real_rest")) + Decimal(amount)))
    return ET.tostring(root)


def existing_statement(
    database,
    *,
    gift=False,
    gift_amount="17.23",
    gift_narrative=None,
    gift_copies=1,
    full_sale=False,
    fee_narrative="Банка по исполнению расчетов на ФР (МБ и СПБ) за 22.01.2030 (ставка по тарифу 0,02%).",
):
    from test_statement_import_mybroker_metadata import metadata_xml

    from hermes_finance.persistence import BrokerMonthApply, Instrument
    from hermes_finance.services import broker_money
    from hermes_finance.services.statement_payout_adapter import reviewed_payout_intent

    scope = _broker_month_setup(database)
    with database.session_factory() as session:
        session.get(Instrument, 1).instrument_type = "bond"
        if full_sale:
            _map_synthetic_stock(session)
        session.commit()
    trades = typed_bond_intake_xml(sell=True, copies=2)
    if full_sale:
        trades = _without_stock_position(_add_synthetic_stock_and_pending(trades))
    raw = add_synthetic_posting(
        trades,
        "Перевод",
        'погашение купона 4B02-00-12345-A-001P (Биржевые облигации АО "Synthetic") д.ф.20.01.30',
        "10.00",
        "2030-01-21",
    )
    raw = add_synthetic_posting(
        raw,
        "Комиссия",
        fee_narrative,
        "-1.25",
        "2030-01-22",
    )
    if gift:
        for _ in range(gift_copies):
            raw = add_synthetic_posting(
                raw,
                "Перевод",
                gift_narrative
                or "Выплата по поручению клиента в рамках Акция в подарок в соответствии с Правилами проведения акции.",
                gift_amount,
                "2030-01-23",
            )
    raw = metadata_xml(raw)
    client = TestClient(create_app(database=database))
    source = _broker_month_apply(client, scope, _broker_month_preview(client, scope, raw), raw)
    assert source.status_code == 200, source.text
    source = source.json()
    with database.session_factory() as session:
        base = session.get(BrokerMonthApply, "synthetic-batch")
        row = next(
            r
            for r in source["accepted"]["document"]["money"]
            if r["date"] == "2030-01-21" and Decimal(r["amount"]) == Decimal("10.00")
        )
        facts = [
            {
                "document_sha256": source["accepted"]["document"]["document_sha256"],
                "ordinal": row["ordinal"],
                "kind": "coupon",
                "instrument_id": 1,
                "isin": session.get(Instrument, 1).isin,
                "net_kopecks": 1000,
                "date": row["date"],
                "pdf_sha256": "f" * 64,
            }
        ]
        intent, plan = reviewed_payout_intent(
            session,
            base_request_id=base.request_id,
            originals=[(FILENAME, raw)],
            facts=facts,
            review_reference="synthetic-original-review",
        )
        broker_money.apply_money(
            session,
            intent,
            [(FILENAME, raw)],
            request_id="existing-net-payout",
            confirmation_digest=plan["confirmation_digest"],
        )
    return client, scope, raw, source


def accept_bookkeeping(client, scope, raw, source):
    from test_statement_import_mybroker_metadata import section_apply, section_preview

    intent = {
        "contract_version": "mybroker-section-disposition-v1",
        **scope,
        "base_request_id": "synthetic-batch",
        "import_id": source["import_id"],
        "sections": [{"section": s} for s in ["4_Transfers", "5_UFSR", "source_bookkeeping"]],
    }
    preview = section_preview(client, intent, raw)
    assert preview.status_code == 200, preview.text
    assert preview.json()["can_apply"], preview.json()["exceptions"]
    saved = section_apply(client, intent, raw, preview.json())
    assert saved.status_code == 200, saved.text
    assert all(s["disposition_status"] == "effective" for s in saved.json()["sections"])
    return intent, preview.json()


def bonus_review(source):
    from hermes_finance.statement_import.mybroker import digest

    row = next(r for r in source["accepted"]["document"]["money"] if r["date"] == "2030-01-23")
    return {
        "seed": {"import_id": source["import_id"], "section": "money", "ordinal": row["ordinal"]},
        "row_fingerprint": digest(row),
        "reference": "synthetic-reviewed-broker-bonus",
        "confirmed_broker_bonus": True,
    }


def test_repeated_snapshot_reads_are_equivalent_and_later_changes_still_block(
    database, monkeypatch
):
    from sqlalchemy import event

    from hermes_finance import database as database_module
    from hermes_finance.database import coherent_read_snapshot
    from hermes_finance.persistence import Instrument
    from hermes_finance.services.broker_money import read_money

    client, scope, raw, source = existing_statement(database)
    accept_bookkeeping(client, scope, raw, source)
    intent = {"base_request_id": "synthetic-batch"}
    files = {"file": (FILENAME, raw, "application/xml")}
    preview = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=files,
        data={"intent": json.dumps(intent)},
    ).json()
    response = client.post(
        "/api/broker-months/statement-evidence/apply",
        files=files,
        data={
            "confirmation": json.dumps(
                {
                    **intent,
                    "request_id": "cached-evidence",
                    "confirmation_digest": preview["confirmation_digest"],
                }
            )
        },
    )
    assert response.status_code == 200, response.text
    selects = []

    def count(_connection, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(True)

    event.listen(database.engine, "before_cursor_execute", count)
    try:
        with database.session_factory() as session, coherent_read_snapshot(session):
            first = read_money(session, "cached-evidence")
            first_count = len(selects)
            again = read_money(session, "cached-evidence")
            repeated_count = len(selects) - first_count
            assert first == again
            assert all(t["effective"] for t in first["targets"])
            assert repeated_count * 3 < first_count
            with monkeypatch.context() as uncached:
                uncached.setattr(
                    database_module,
                    "_snapshot_read",
                    lambda s, n, k, build, select: select(build()),
                )
                assert read_money(session, "cached-evidence") == first
        with database.session_factory() as writer:
            writer.get(Instrument, 1).name = "Changed after the snapshot"
            writer.commit()
        with database.session_factory() as reader:
            changed = read_money(reader, "cached-evidence")
            assert not all(t["effective"] for t in changed["targets"])
            assert "statement_money_instrument_changed" in changed["exceptions"]
    finally:
        event.remove(database.engine, "before_cursor_execute", count)


@pytest.mark.parametrize("gift", [False, True])
def test_existing_source_enrichment_preserves_payout_cash_and_ignores_non_economic_rows(
    database, gift
):
    from sqlalchemy import select

    from hermes_finance.persistence import (
        BrokerMonthApply,
        CashBalance,
        ExecutedTrade,
        ExternalFlow,
        HistoricalOwnerFlow,
        InvestmentCashFlow,
        MyBrokerImport,
        PositionSnapshot,
    )
    from hermes_finance.services.broker_money import material

    client, scope, raw, source = existing_statement(database, gift=gift)
    models = [
        CashBalance,
        ExecutedTrade,
        InvestmentCashFlow,
        MyBrokerImport,
        PositionSnapshot,
        ExternalFlow,
        HistoricalOwnerFlow,
    ]
    with database.session_factory() as session:
        before = {
            model.__tablename__: [material(r) for r in session.scalars(select(model))]
            for model in models
        }
        source_before = material(session.get(BrokerMonthApply, "synthetic-batch"))
    accept_bookkeeping(client, scope, raw, source)
    request = {"base_request_id": "synthetic-batch"}
    files = {"file": (FILENAME, raw, "application/xml")}
    preview = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=files,
        data={"intent": json.dumps(request)},
    )
    assert preview.status_code == 200, preview.text
    confirmation = {
        **request,
        "request_id": "trade-fee-proof",
        "confirmation_digest": preview.json()["confirmation_digest"],
    }
    for attempt in range(2):
        saved = client.post(
            "/api/broker-months/statement-evidence/apply",
            files=files,
            data={"confirmation": json.dumps(confirmation)},
        )
        assert saved.status_code == 200, saved.text
        result = saved.json()
        assert result["duplicate"] == bool(attempt)
        assert all(t["effective"] for t in result["targets"])
        assert [t["role"] for t in result["targets"]].count("trade") == 2
        assert not any(t["role"] in {"account_fee", "broker_bonus"} for t in result["targets"])
        assert result["exceptions"] == []
    month = scope["reporting_month_id"]
    context = client.get(f"/api/months/{month}/draft-payouts").json()
    assert context["eligible_positions"] == 1
    readiness = client.get(f"/api/months/{month}/close-readiness").json()
    assert readiness["can_close"] is True
    assert all(
        t["effective"]
        for t in client.get("/api/broker-months/existing-net-payout").json()["targets"]
    )
    with database.session_factory() as session:
        assert {
            model.__tablename__: [material(r) for r in session.scalars(select(model))]
            for model in models
        } == before
        assert material(session.get(BrokerMonthApply, "synthetic-batch")) == source_before


def test_owner_ignored_commission_and_promo_gift_are_source_evidence_not_money_targets(
    database,
):
    from hermes_finance.statement_import.broker_intake_evidence import read_intake_evidence

    _client, _scope, raw, _source = existing_statement(database, gift=True)
    evidence = read_intake_evidence(raw, FILENAME)

    assert [item["reason"] for item in evidence["ignored_money"]] == [
        "broker_fee_excluded",
        "broker_promo_gift_excluded",
    ]
    assert len({item["ordinal"] for item in evidence["ignored_money"]}) == 2
    assert all(len(item["row_fingerprint"]) == 64 for item in evidence["ignored_money"])


def test_ignored_money_receipt_cannot_be_used_for_another_original(database):
    from hermes_finance.persistence import MyBrokerImport
    from hermes_finance.services.broker_statement_money import effective_statement_occurrence

    client, scope, raw, source = existing_statement(database, gift=True)
    accept_bookkeeping(client, scope, raw, source)
    request = {"base_request_id": "synthetic-batch"}
    files = {"file": (FILENAME, raw, "application/xml")}
    preview = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=files,
        data={"intent": json.dumps(request)},
    )
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    saved = client.post(
        "/api/broker-months/statement-evidence/apply",
        files=files,
        data={
            "confirmation": json.dumps(
                {
                    **request,
                    "request_id": "exact-original-proof",
                    "confirmation_digest": plan["confirmation_digest"],
                }
            )
        },
    )
    assert saved.status_code == 200, saved.text

    with database.session_factory() as session:
        import_id = source["import_id"]
        original = session.get(MyBrokerImport, import_id)
        money = {row["ordinal"]: row for row in json.loads(original.normalized_json)["money"]}
        for ignored in plan["statement_evidence"]["typed_evidence"]["ignored_money"]:
            row = money[ignored["ordinal"]]
            assert effective_statement_occurrence(session, import_id, row)
            assert not effective_statement_occurrence(session, import_id + 1, row)


@pytest.mark.parametrize(
    "description",
    [
        "Выплата по поручению клиента в рамках Другая программа в соответствии с Правилами проведения акции.",
        "Возврат выплаты по поручению клиента в рамках Акция в подарок в соответствии с Правилами проведения акции.",
    ],
)
def test_other_promotional_or_reversal_rows_are_not_ignored(description):
    from hermes_finance.statement_import.broker_intake_evidence import read_intake_evidence

    raw = add_synthetic_posting(
        typed_bond_intake_xml(sell=False, copies=1),
        "Перевод",
        description,
        "17.23",
        "2030-01-23",
    )
    assert not read_intake_evidence(raw, FILENAME)["ignored_money"]


def test_broker_bonus_no_longer_changes_financial_returns_or_close_gate(database):
    client, scope, raw, source = existing_statement(database, gift=True)
    accept_bookkeeping(client, scope, raw, source)
    files = {"file": (FILENAME, raw, "application/xml")}
    request = {"base_request_id": "synthetic-batch"}
    preview = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=files,
        data={"intent": json.dumps(request)},
    )
    assert preview.status_code == 200, preview.text
    saved = client.post(
        "/api/broker-months/statement-evidence/apply",
        files=files,
        data={
            "confirmation": json.dumps(
                {
                    **request,
                    "request_id": "ignored-fee-gift-proof",
                    "confirmation_digest": preview.json()["confirmation_digest"],
                }
            )
        },
    )
    assert saved.status_code == 200, saved.text
    result = saved.json()
    assert not any(
        target["role"] in {"account_fee", "broker_bonus"} for target in result["targets"]
    )
    assert [target["role"] for target in result["targets"]].count("trade") == 2
    assert result["exceptions"] == []
    assert client.get(f"/api/months/{scope['reporting_month_id']}/close-readiness").json()[
        "can_close"
    ]
    month = client.get(f"/api/months/{scope['reporting_month_id']}/draft-payouts").json()
    assert month["eligible_positions"] == 1


@pytest.mark.parametrize("case", ["stale_aba", "rollback", "wrong_original", "client_amount"])
def test_statement_evidence_rejects_changed_context_or_client_facts_and_rolls_back(
    database, monkeypatch, case
):
    from sqlalchemy import select
    from test_statement_import_mybroker_endpoints import _all_month_tables

    from hermes_finance.persistence import CashBalance
    from hermes_finance.services import broker_money
    from hermes_finance.statement_import.mybroker import MyBrokerError

    client, scope, raw, source = existing_statement(database)
    accept_bookkeeping(client, scope, raw, source)
    request = {"base_request_id": "synthetic-batch"}
    files = {"file": (FILENAME, raw, "application/xml")}
    plan = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=files,
        data={"intent": json.dumps(request)},
    ).json()
    confirmation = {
        **request,
        "request_id": "guarded-evidence",
        "confirmation_digest": plan["confirmation_digest"],
    }
    if case == "stale_aba":
        with database.session_factory() as session:
            cash = session.scalar(select(CashBalance))
            amount = cash.amount_kopecks
            cash.amount_kopecks += 1
            session.commit()
            cash.amount_kopecks = amount
            session.commit()
    elif case == "rollback":
        stage = broker_money.stage_money

        def fail_after_stage(*args, **kwargs):
            stage(*args, **kwargs)
            raise MyBrokerError("synthetic_stage_failure")

        monkeypatch.setattr(broker_money, "stage_money", fail_after_stage)
    elif case == "wrong_original":
        files = {
            "file": (
                FILENAME,
                raw.replace(b'bank_tax="2.45"', b'bank_tax="2.46"'),
                "application/xml",
            )
        }
    else:
        confirmation["amount_kopecks"] = 0
    before = _all_month_tables(database)
    response = client.post(
        "/api/broker-months/statement-evidence/apply",
        files=files,
        data={"confirmation": json.dumps(confirmation)},
    )
    assert response.status_code == (422 if case == "client_amount" else 409), response.text
    if case == "stale_aba":
        assert "statement_evidence_preview_stale" in response.text
    assert _all_month_tables(database) == before


@pytest.mark.parametrize("case", ["inactive_account", "wrong_account_type", "changed_projection"])
def test_fresh_statement_evidence_requires_unchanged_active_source(database, case):
    from sqlalchemy import select
    from test_statement_import_mybroker_endpoints import _all_month_tables

    from hermes_finance.persistence import Account, CashBalance

    client, scope, raw, source = existing_statement(database)
    with database.session_factory() as session:
        if case == "changed_projection":
            session.scalar(select(CashBalance)).amount_kopecks += 1
        else:
            account = session.get(Account, scope["account_id"])
            if case == "inactive_account":
                account.status = "frozen"
            else:
                account.account_type = "deposit"
        session.commit()
    before = _all_month_tables(database)
    response = client.post(
        "/api/broker-months/statement-evidence/preview",
        files={"file": (FILENAME, raw, "application/xml")},
        data={"intent": json.dumps({"base_request_id": "synthetic-batch"})},
    )
    assert response.status_code == 422, response.text
    assert (
        "source_projection_changed"
        if case == "changed_projection"
        else "active_brokerage_account_required"
    ) in response.text
    assert _all_month_tables(database) == before


def test_statement_evidence_confirmation_is_bound_to_physical_database(database):
    from test_statement_import_mybroker_endpoints import _all_month_tables

    from hermes_finance.database import create_database
    from hermes_finance.services import backups, broker_money

    client, scope, raw, source = existing_statement(database)
    accept_bookkeeping(client, scope, raw, source)
    request = {"base_request_id": "synthetic-batch"}
    files = {"file": (FILENAME, raw, "application/xml")}
    plan = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=files,
        data={"intent": json.dumps(request)},
    ).json()
    snapshot = backups.create_backup(database)
    clone = create_database(backups.backup_directory(database) / snapshot.name)
    try:
        with database.session_factory() as original, clone.session_factory() as copied:
            assert broker_money._dependencies(original) == broker_money._dependencies(copied)
        copied_client = TestClient(create_app(database=clone))
        copied_plan = copied_client.post(
            "/api/broker-months/statement-evidence/preview",
            files=files,
            data={"intent": json.dumps(request)},
        ).json()
        assert plan["physical_incarnation"] != copied_plan["physical_incarnation"]
        assert plan["confirmation_digest"] != copied_plan["confirmation_digest"]
        before = _all_month_tables(clone)
        response = copied_client.post(
            "/api/broker-months/statement-evidence/apply",
            files=files,
            data={
                "confirmation": json.dumps(
                    {
                        **request,
                        "request_id": "old-physical-preview",
                        "confirmation_digest": plan["confirmation_digest"],
                    }
                )
            },
        )
        assert response.status_code == 409 and "statement_evidence_preview_stale" in response.text
        assert _all_month_tables(clone) == before
    finally:
        clone.engine.dispose()


@pytest.mark.parametrize(
    "case",
    [
        "unconfirmed",
        "fingerprint",
        "wrong_seed",
        "ordinary_cash",
        "coupon",
        "zero",
        "negative",
        "duplicate",
    ],
)
def test_bonus_proof_cannot_waive_missing_confirmation_identity_or_source_semantics(database, case):
    from test_statement_import_mybroker_endpoints import _all_month_tables

    fixture = {"gift": True}
    if case in {"zero", "negative"}:
        fixture["gift_amount"] = "0.00" if case == "zero" else "-17.23"
    elif case == "ordinary_cash":
        fixture["gift_narrative"] = "Incoming money with no reviewed bonus basis"
    elif case == "coupon":
        fixture["gift_narrative"] = (
            'погашение купона 4B02-00-12345-A-001P (Биржевые облигации АО "Synthetic") д.ф.20.01.30'
        )
    elif case == "duplicate":
        fixture["gift_copies"] = 2
    client, scope, raw, source = existing_statement(database, **fixture)
    review = bonus_review(source)
    if case == "unconfirmed":
        review["confirmed_broker_bonus"] = False
    elif case == "fingerprint":
        review["row_fingerprint"] = "0" * 64
    elif case == "wrong_seed":
        review["seed"]["import_id"] += 100
    before = _all_month_tables(database)
    response = client.post(
        "/api/broker-months/statement-evidence/preview",
        files={"file": (FILENAME, raw, "application/xml")},
        data={
            "intent": json.dumps({"base_request_id": "synthetic-batch", "broker_bonuses": [review]})
        },
    )
    assert response.status_code == 422, response.text
    assert _all_month_tables(database) == before


def test_statement_money_never_accepts_promo_gift_as_a_financial_target(database):
    from test_statement_import_mybroker_endpoints import _all_month_tables

    client, scope, raw, source = existing_statement(database, gift=True)
    accept_bookkeeping(client, scope, raw, source)
    before = _all_month_tables(database)
    preview = client.post(
        "/api/broker-months/statement-evidence/preview",
        files={"file": (FILENAME, raw, "application/xml")},
        data={
            "intent": json.dumps(
                {"base_request_id": "synthetic-batch", "broker_bonuses": [bonus_review(source)]}
            )
        },
    )
    assert preview.status_code == 422
    assert "broker_bonus_review_not_supported" in preview.text
    assert _all_month_tables(database) == before


def _add_synthetic_stock_and_pending(
    raw,
    *,
    isin="RU000A000002",
    active_type="Акции",
    include_bond=True,
    include_nkd=False,
    repo=False,
    add_pending=False,
):
    root = ET.fromstring(raw)
    ns = "{MyBroker}"
    positions = root.find(f".//{ns}Positions//{ns}active_type_Collection")
    stock_group = deepcopy(positions[-1])
    stock_details = stock_group.find(f"{ns}Details_Collection")
    stock_node = deepcopy(stock_details[0])
    stock_details.clear()
    stock_node.set("active_type", active_type)
    stock_node.set("active_name", "Synthetic stock")
    stock_node.set("ISIN1", isin)
    stock_node.set("income_rest", "5")
    stock_node.set("income_volume", "500.00")
    stock_node.set("real_rest", "3")
    stock_node.set("real_volume", "300.00")
    stock_node.set("forward_rest", "4" if add_pending else "3")
    stock_details.append(stock_node)
    positions.append(stock_group)

    trades_table = root.find(f"{ns}Trades/{ns}Report/{ns}Tablix2")
    trades_collection = trades_table.find(f"{ns}Details_Collection")
    trade_template = deepcopy(trades_collection[0])
    if not include_bond:
        trades_collection.clear()
        money_rows = root.find(f".//{ns}Trades2//{ns}rn_Collection")
        money_template = deepcopy(money_rows[-1])
        money_rows.clear()
        # Reset bond position quantity delta to zero when bond trades are removed.
        bond_pos = root.find(f".//{ns}Details[@active_type='Облигации']")
        bond_pos.set("income_rest", bond_pos.get("real_rest"))
        cash = root.find(f".//{ns}Details[@active_name='RUB']")
        cash.set("real_rest", cash.get("income_rest"))
    else:
        money_rows = root.find(f".//{ns}Trades2//{ns}rn_Collection")
        money_template = deepcopy(money_rows[-1])

    stock_trade = deepcopy(trade_template)
    stock_trade.set("trade_no", "19000000001\r\n2900000001")
    stock_trade.set("isin_reg", isin)
    stock_trade.set("p_name", "Synthetic stock")
    stock_trade.set("qty", "-2")
    stock_trade.set("Price", "100.00")
    stock_trade.set("summ_trade", "200.00")
    stock_trade.set("bank_tax", "0.60")
    if include_nkd:
        stock_trade.set("summ_nkd", "1.00")
    else:
        stock_trade.attrib.pop("summ_nkd", None)
    if repo:
        stock_trade.set("repo_no", "R1")
    trades_collection.append(stock_trade)

    for operation, description, amount in (
        ("Расчеты по сделке 19000000001", "c Synthetic stock", "200.00"),
        ("Комиссия по сделке 19000000001", "по сделке с Synthetic stock", "-0.60"),
    ):
        row = deepcopy(money_template)
        row.find(f"{ns}oper_type").set("oper_type", operation)
        row.find(f".//{ns}comment").set("comment", description)
        row.find(f".//{ns}p_code[@volume]").set("volume", amount)
        money_rows.append(row)
    for row in list(money_rows)[:-1]:
        for tag, key in (
            ("Textbox83", "money_volume"),
            ("Textbox84", "all_volume"),
            ("Textbox93", "debet_volume"),
        ):
            summary = row.find(f".//{ns}{tag}")
            if summary is not None:
                summary.set(key, "")

    cash = root.find(f".//{ns}Details[@active_name='RUB']")
    cash.set("real_rest", str(Decimal(cash.get("real_rest")) + Decimal("200.00") - Decimal("0.60")))
    if add_pending:
        cash.set("forward_rest", str(Decimal(cash.get("real_rest")) - Decimal("100.30")))
        trades_report = root.find(f"{ns}Trades/{ns}Report")
        assert trades_report is not None
        existing_pending = trades_report.find(f"{ns}Tablix3")
        if existing_pending is not None:
            trades_report.remove(existing_pending)
        pending_table = ET.SubElement(
            trades_report,
            f"{ns}Tablix3",
            {
                "Textbox167": "Количество актива⁷,\nшт./грамм",
                "Textbox168": "Цена",
                "Textbox35": "Сумма сделки в валюте сделки⁸",
                "Textbox173": "Сумма сделки \r\nв валюте расчетов⁸",
                "Textbox178": "\r\nКомиссия\r\nбанка",
                "Textbox161": "Ставка\r\nрепо/своп,\r\n%⁹",
                "Textbox13": "№ пары\r\nрепо/своп",
                "Textbox137": "⁶ Места заключения сделок: МБ ФР — Московская биржа Фондовый рынок; ВР — Валютный рынок и рынок драгоценных металлов; МБ СР — Московская биржа Срочный рынок;",
                "Textbox138": "СПБ — Санкт-Петербургская биржа; OTC НРД — внебиржевой рынок с расчетами в Национальном Расчетном Депозитарии; ОТС - Внебиржевая торговля.",
                "Textbox112": '⁷ Количество актива со знаком "-" применяется для отражения направления движения актива в результате исполнения сделки: указание знака "-" означает выбытие актива; без знака - поступление актива',
                "Textbox121": "⁸ В случае сделки по облигации, сумма включает НКД.",
                "Textbox127": "⁹  Указывается ставка в % годовых. С 19.08.2024г., за исключением сделок репо с ценными бумагами на МБ ФР, указывается годовая ставка за день при базисе 365 дней",
                "Textbox156": "¹⁰ ",
            },
        )
        pending_collection = ET.SubElement(pending_table, f"{ns}Details2_Collection")
        ET.SubElement(
            pending_collection,
            f"{ns}Details2",
            {
                "trade_no1": "19000000099\r\n-2900000099",
                "db_time2": "31.01.2030 15:30:00\r\n 31.01.2030 15:30:00",
                "save_settlement_date3": "01.02.2030",
                "save_depo_settlement_date3": "01.02.2030",
                "settlement_time2": "01.02.2030 1:15:00\r\n ",
                "acc_code2": "1234567-000",
                "place_name2": "МБ ФР",
                "isin_reg1": isin,
                "p_name2": "Synthetic stock",
                "qty2": "1.0000000000",
                "Price2": "100.00000000",
                "summ_trade2": "100.00",
                "curr_calc2": "RUB",
                "bank_tax2": "0.30",
                "Textbox16": "RUB",
                "repo_no1": "",
            },
        )
    return ET.tostring(root)


def _without_stock_position(raw):
    root = ET.fromstring(raw)
    groups = root.find(".//{MyBroker}Positions//{MyBroker}active_type_Collection")
    groups.remove(groups[-1])
    return ET.tostring(root)


def _map_synthetic_stock(session):
    from hermes_finance.services.broker_identity_mappings import confirm_mapping
    from hermes_finance.services.instruments import create_instrument
    from hermes_finance.statement_import.mybroker import PROVIDER

    stock = create_instrument(
        session, name="Synthetic stock", instrument_type="stock", isin="RU000A000002"
    )
    confirm_mapping(
        session,
        provider=PROVIDER,
        subject_kind="instrument",
        provider_identity=stock.isin,
        hermes_target_id=stock.id,
        observed_isin=stock.isin,
    )


@pytest.mark.parametrize("include_bond", [True, False])
@pytest.mark.parametrize("gift", [False, True])
@pytest.mark.parametrize("full_sale", [False, True])
def test_stock_trades_with_pending_captions_and_fees_or_bonus_allow_close(
    database, include_bond, gift, full_sale
):
    from test_statement_import_mybroker_metadata import metadata_xml

    from hermes_finance.persistence import Instrument
    from hermes_finance.services.broker_identity_mappings import confirm_mapping
    from hermes_finance.services.instruments import create_instrument
    from hermes_finance.statement_import.broker_intake_evidence import read_intake_evidence
    from hermes_finance.statement_import.mybroker import PROVIDER

    scope = _broker_month_setup(database)
    with database.session_factory() as session:
        session.get(Instrument, 1).instrument_type = "bond"
        stock = create_instrument(
            session,
            name="Synthetic stock",
            instrument_type="stock",
            isin="RU000A000002",
        )
        if full_sale:
            confirm_mapping(
                session,
                provider=PROVIDER,
                subject_kind="instrument",
                provider_identity="RU000A000002",
                hermes_target_id=stock.id,
                observed_isin="RU000A000002",
            )
        session.commit()

    raw = _add_synthetic_stock_and_pending(
        typed_bond_intake_xml(sell=False, copies=1),
        include_bond=include_bond,
        add_pending=not full_sale,
    )
    if full_sale:
        raw = _without_stock_position(raw)
    raw = add_synthetic_posting(
        raw,
        "Комиссия",
        "Банка по исполнению расчетов на ФР (МБ и СПБ) за 22.01.2030 (ставка по тарифу 0,02%).",
        "-1.25",
        "2030-01-22",
    )
    if gift:
        raw = add_synthetic_posting(
            raw,
            "Перевод",
            "Выплата по поручению клиента в рамках Акция в подарок в соответствии с Правилами проведения акции.",
            "17.23",
            "2030-01-23",
        )
    raw = metadata_xml(raw)

    evidence = read_intake_evidence(raw, FILENAME)
    assert bool(evidence["issues"]) == full_sale, evidence["issues"]
    assert len(evidence["nkd_cohorts"]) == int(include_bond)
    assert len(evidence["account_fees"]) == 1

    client = TestClient(create_app(database=database))
    preview = _broker_month_preview(client, scope, raw)
    assert preview["can_apply"], preview["conflicts"]
    source = _broker_month_apply(client, scope, preview, raw)
    assert source.status_code == 200, source.text
    source = source.json()

    # Pending T+1 trade captions must also pass section bookkeeping disposition.
    accept_bookkeeping(client, scope, raw, source)

    request = {"base_request_id": "synthetic-batch"}
    files = {"file": (FILENAME, raw, "application/xml")}
    ev_preview = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=files,
        data={"intent": json.dumps(request)},
    )
    assert ev_preview.status_code == 200, ev_preview.text
    saved = client.post(
        "/api/broker-months/statement-evidence/apply",
        files=files,
        data={
            "confirmation": json.dumps(
                {
                    **request,
                    "request_id": "stock-and-fee-proof",
                    "confirmation_digest": ev_preview.json()["confirmation_digest"],
                }
            )
        },
    )
    assert saved.status_code == 200, saved.text
    result = saved.json()
    assert all(t["effective"] for t in result["targets"])
    assert [t["role"] for t in result["targets"]].count("account_fee") == 0
    assert [t["role"] for t in result["targets"]].count("broker_bonus") == 0
    expected_ignored = {"broker_fee_excluded"}
    if gift:
        expected_ignored.add("broker_promo_gift_excluded")
    assert {
        item["reason"]
        for item in result["accepted"]["statement_evidence"]["typed_evidence"]["ignored_money"]
    } == expected_ignored
    assert [t["role"] for t in result["targets"]].count("trade") == 1 + int(include_bond)

    readiness = client.get(f"/api/months/{scope['reporting_month_id']}/close-readiness").json()
    assert readiness["can_close"] is True, readiness["items"]
    assert not any(item["code"] == "money_semantics_unsupported" for item in readiness["items"])


@pytest.mark.parametrize("case", ["stock_with_nkd", "stock_repo", "unknown_active_type"])
def test_non_bond_trade_with_nkd_repo_or_unknown_type_fails_closed(case):
    from hermes_finance.statement_import.broker_intake_evidence import read_intake_evidence

    raw = _add_synthetic_stock_and_pending(
        typed_bond_intake_xml(sell=False, copies=1),
        active_type="Неизвестный тип" if case == "unknown_active_type" else "Акции",
        include_nkd=(case == "stock_with_nkd"),
        repo=(case == "stock_repo"),
    )
    evidence = read_intake_evidence(raw, FILENAME)
    assert any(issue["code"] == "typed_bond_cash_evidence_required" for issue in evidence["issues"])


def test_two_originals_monthly_import_preserves_prior_authority_on_one_database(database):
    from test_statement_import_historical_owner_flows import attest, section_cash_xml
    from test_statement_import_mybroker import ACCOUNT
    from test_statement_import_mybroker_endpoints import _all_month_tables
    from test_statement_import_mybroker_metadata import section_apply, section_preview

    from hermes_finance.domain.historical_owner_flows import SECTION_FLOW_CONTRACT, OwnerFlowIntent
    from hermes_finance.persistence import CashBalance, PositionSnapshot
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.broker_identity_mappings import confirm_mapping
    from hermes_finance.services.external_flows import (
        classify_external_flow,
        create_external_flow,
        create_external_transfer_link,
    )
    from hermes_finance.statement_import.mybroker import PROVIDER

    bank_number = "00000000000000000003"
    with database.session_factory() as session:
        bank = create_account(
            session, name="Synthetic bank", account_type="cash", external_code=bank_number
        )
        bank_id = bank.id
        other = create_account(session, name="Synthetic second brokerage", account_type="brokerage")
        other_id = other.id
        for alias in ("7654321", "7654321-000"):
            confirm_mapping(
                session,
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=alias,
                hermes_target_id=other_id,
            )

    client, scope, first_xml, first = existing_statement(database, gift=True, full_sale=True)
    second_scope = {**scope, "account_id": other_id}
    with database.session_factory() as session:
        link = create_external_transfer_link(session, transfer_key="synthetic-linked-bank-posting")
        for account_id, direction, kind in (
            (bank_id, "withdrawal", "external_withdrawal"),
            (other_id, "contribution", "external_contribution"),
        ):
            leg = create_external_flow(
                session,
                reporting_month_id=scope["reporting_month_id"],
                account_id=account_id,
                event_date=date(2030, 1, 20),
                boundary_amount="7.00",
                direction=direction,
                kind=kind,
                scope_membership="stable_in_scope",
                transfer_link_id=link.id,
                source="synthetic-bank-statement",
            )
            credit_id = leg.id
        assert (
            classify_external_flow(session, credit_id, scope="portfolio").value
            == "internal_transfer"
        )

    root = ET.fromstring(section_cash_xml())
    position = root.find(".//{MyBroker}Details[@ISIN1]")
    position.set("active_type", "Облигации")
    position.set("active_name", "Synthetic bond")
    root.find(".//{MyBroker}Details[@active_name='RUB']").set("real_rest", "412.34")
    second_xml = add_synthetic_posting(
        ET.tostring(root), "Перевод", f"из АО Synthetic bank со счёта {bank_number}", "7.00"
    ).replace(ACCOUNT.encode(), b"7654321-000")
    second_name = FILENAME.replace("1234567", "7654321")
    second_plan = _broker_month_preview(client, second_scope, second_xml, filename=second_name)
    second_save = _broker_month_apply(
        client, second_scope, second_plan, second_xml, "second-source", filename=second_name
    )
    assert second_save.status_code == 200, second_save.text
    second = second_save.json()
    accept_bookkeeping(client, scope, first_xml, first)
    section = {
        "contract_version": "mybroker-section-disposition-v1",
        **second_scope,
        "base_request_id": "second-source",
        "import_id": second["import_id"],
        "sections": [{"section": "4_Transfers"}, {"section": "5_UFSR"}],
    }
    section_plan = section_preview(client, section, second_xml, filename=second_name).json()
    assert section_plan["can_apply"], section_plan
    assert (
        section_apply(
            client,
            section,
            second_xml,
            section_plan,
            request_id="second-sections",
            filename=second_name,
        ).status_code
        == 200
    )

    second_files = {"file": (second_name, second_xml, "application/xml")}
    funding_intent = {
        "contract_version": "broker_money_v2",
        **second_scope,
        "base_request_id": "second-source",
        "money_decisions": [
            {
                "role": "account_funding",
                "seed": {
                    "import_id": second["import_id"],
                    "ordinal": 0,
                },
            }
        ],
    }
    funding_preview = client.post(
        "/api/broker-months/preview",
        files=second_files,
        data={"intent": json.dumps(funding_intent)},
    ).json()
    (proposal,) = funding_preview["decisions"]
    assert proposal["blockers"] == ["owner_cash_claims_missing"]
    flow = OwnerFlowIntent.model_validate(proposal["owner_flow_intent"])
    assert flow.evidence_version == SECTION_FLOW_CONTRACT
    with database.session_factory() as session:
        funding_intent["money_decisions"][0]["owner_flow_intent"] = attest(
            session, flow
        ).model_dump(mode="json")
    reviewed = client.post(
        "/api/broker-months/preview",
        files=second_files,
        data={"intent": json.dumps(funding_intent)},
    ).json()
    assert reviewed["can_apply"], reviewed["blockers"]
    funding_data = {
        "confirmation": json.dumps(
            {
                **funding_intent,
                "request_id": "second-funding",
                "confirmation_digest": reviewed["confirmation_digest"],
            }
        )
    }
    funding_save = client.post("/api/broker-months/apply", files=second_files, data=funding_data)
    assert funding_save.status_code == 200, funding_save.text
    internal_plan = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=second_files,
        data={"intent": json.dumps({"base_request_id": "second-source"})},
    )
    assert internal_plan.status_code == 200, internal_plan.text
    (matched,) = internal_plan.json()["statement_evidence"]["typed_evidence"]["internal_funding"]
    assert matched["credit_id"] == credit_id
    internal_data = {
        "confirmation": json.dumps(
            {
                "base_request_id": "second-source",
                "request_id": "second-linked-funding",
                "confirmation_digest": internal_plan.json()["confirmation_digest"],
            }
        )
    }
    coupled = client.post(
        "/api/broker-months/statement-evidence/apply", files=second_files, data=internal_data
    )
    assert coupled.status_code == 200, coupled.text
    prior_requests = ("existing-net-payout", "section-proof", "second-sections", "second-funding")
    prior = {
        request: client.get(f"/api/broker-months/{request}").json()["accepted"]
        for request in prior_requests
    }

    first_files = {"file": (FILENAME, first_xml, "application/xml")}
    intent = {"base_request_id": "synthetic-batch"}
    evidence = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=first_files,
        data={"intent": json.dumps(intent)},
    )
    assert evidence.status_code == 200, evidence.text
    evidence_data = {
        "confirmation": json.dumps(
            {
                **intent,
                "request_id": "first-statement-money",
                "confirmation_digest": evidence.json()["confirmation_digest"],
            }
        )
    }
    saved = client.post(
        "/api/broker-months/statement-evidence/apply", files=first_files, data=evidence_data
    )
    assert saved.status_code == 200, saved.text
    readback = client.get("/api/broker-months/first-statement-money").json()
    assert readback["accepted"] == saved.json()["accepted"]
    assert all(t["effective"] for t in readback["current_targets"])
    assert {t["role"] for t in readback["current_targets"]} == {"coupon", "trade"}
    for request in prior_requests:
        read = client.get(f"/api/broker-months/{request}").json()
        assert read["accepted"] == prior[request]
        assert all(t["effective"] for t in read.get("targets", []))
        assert all(s["disposition_status"] == "effective" for s in read.get("sections", [])), (
            request,
            [(s["section"], s["disposition_status"]) for s in read["sections"]],
            read.get("exceptions"),
        )
    readiness = client.get(f"/api/months/{scope['reporting_month_id']}/close-readiness").json()
    assert readiness["can_close"], readiness["items"]

    tables = _all_month_tables(database)
    assert len(tables["historical_owner_flows"]) == 1
    assert len(tables["investment_cash_flows"]) == 1
    assert len(tables["external_flows"]) == 2
    for source in (first, second):
        accepted = source["accepted"]
        with database.session_factory() as session:
            cash = session.get(CashBalance, accepted["cash_id"])
            assert cash.amount_kopecks == int(
                Decimal(accepted["document"]["rub_money"][0]["ending_amount"]) * 100
            )
            assert len(accepted["position_ids"]) == 1
            position = session.get(PositionSnapshot, accepted["position_ids"][0])
            assert position.quantity == Decimal(
                accepted["document"]["positions"][0]["actual_quantity"]
            )

    assert _broker_month_apply(
        client, second_scope, second_plan, second_xml, "second-source", filename=second_name
    ).json()["duplicate"]
    assert client.post("/api/broker-months/apply", files=second_files, data=funding_data).json()[
        "duplicate"
    ]
    assert client.post(
        "/api/broker-months/statement-evidence/apply", files=first_files, data=evidence_data
    ).json()["duplicate"]
    assert client.post(
        "/api/broker-months/statement-evidence/apply", files=second_files, data=internal_data
    ).json()["duplicate"]
    assert (
        client.post(
            "/api/broker-months/statement-evidence/preview",
            files=first_files,
            data={"intent": json.dumps(intent)},
        ).json()["existing_request_id"]
        == "first-statement-money"
    )
    assert _all_month_tables(database) == tables


@pytest.mark.parametrize("explicit_tax", [False, True])
def test_exact_fee_and_promo_change_analytical_result_without_changing_cash(database, explicit_tax):
    from test_statement_import_mybroker import ACCOUNT
    from test_statement_import_mybroker_endpoints import _all_month_tables

    from hermes_finance.services.source_intake import read_intake, save_intake
    from hermes_finance.services.source_money_classifications import choose_classification
    from hermes_finance.services.source_monthly_returns import read_monthly_returns

    client, scope, raw, source = existing_statement(database, gift=True)
    accept_bookkeeping(client, scope, raw, source)
    with database.session_factory() as session:
        saved = save_intake(
            session, document=raw, filename=FILENAME, request_id="analytical-original"
        )
        if explicit_tax:
            view = read_intake(session, saved["intake_id"])
            account_fee = next(
                r for r in view["money_classifications"] if r["amount_kopecks"] == -125
            )
            choose_classification(
                session, saved["intake_id"], account_fee["source_reference"], "tax"
            )
    intent = {"base_request_id": "synthetic-batch"}
    files = {"file": (FILENAME, raw, "application/xml")}
    preview = client.post(
        "/api/broker-months/statement-evidence/preview",
        files=files,
        data={"intent": json.dumps(intent)},
    )
    assert preview.status_code == 200, preview.text
    saved = client.post(
        "/api/broker-months/statement-evidence/apply",
        files=files,
        data={
            "confirmation": json.dumps(
                {
                    **intent,
                    "request_id": "analytical-proof",
                    "confirmation_digest": preview.json()["confirmation_digest"],
                }
            )
        },
    )
    assert saved.status_code == 200, saved.text
    snapshot = _all_month_tables(database)
    with database.session_factory() as session:
        report = read_monthly_returns(session, source_account=ACCOUNT)
    (month,) = report.months
    assert month.result.opening_kopecks is not None and month.result.closing_kopecks is not None
    assert month.result.contributions_kopecks == month.result.withdrawals_kopecks == 0
    assert month.coupons_kopecks == 1000
    assert not report.flows
    # Closing cash contains the 0.02% debit, both posted trade fees and the gift.
    expected = (
        month.result.closing_kopecks
        - month.result.opening_kopecks
        + (0 if explicit_tax else 125)
        + 2 * 245
        - 1723
    )
    assert month.result.growth_kopecks == report.period.growth_kopecks == expected
    assert _all_month_tables(database) == snapshot


def test_money_reuses_exact_confirmed_source_and_refuses_tracked_transfer(database):
    from test_statement_import_historical_owner_flows import attest, count, section_cash_xml
    from test_statement_import_mybroker import FILENAME
    from test_statement_import_mybroker_metadata import _section_accept, section_setup

    from hermes_finance.domain.historical_owner_flows import OwnerFlowIntent
    from hermes_finance.persistence import ExternalFlow, HistoricalOwnerFlow, InvestmentCashFlow
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.external_flows import (
        classify_external_flow,
        create_external_flow,
        create_external_transfer_link,
    )

    source_number = "00000000000000000001"
    tracked_number = "00000000000000000002"
    with database.session_factory() as session:
        bank = create_account(
            session,
            name="Synthetic bank account",
            account_type="cash",
            external_code=tracked_number,
        )
        bank_id = bank.id
    root = ET.fromstring(section_cash_xml())
    root.find(".//{MyBroker}comment").set(
        "comment", f"из АО Synthetic bank со счёта {source_number}"
    )
    root.find(".//{MyBroker}Details[@active_name='RUB']").set("real_rest", "412.34")
    raw = ET.tostring(root)
    for day, amount, narration in (
        ("2030-01-18", "5.00", f"из АО Synthetic bank со счёта {source_number}"),
        ("2030-01-19", "6.00", "из АО Synthetic bank"),
        ("2030-01-20", "7.00", f"из АО Synthetic bank со счёта {tracked_number}"),
    ):
        raw = add_synthetic_posting(raw, "Перевод", narration, amount, day)
    client, section, raw = section_setup(database, raw=raw)
    _section_accept(client, section, raw)
    files = {"file": (FILENAME, raw, "application/xml")}

    def intent(ordinal):
        return {
            "contract_version": "broker_money_v2",
            **{k: section[k] for k in ("base_request_id", "reporting_month_id", "account_id")},
            "money_decisions": [
                {
                    "role": "account_funding",
                    "seed": {"import_id": section["import_id"], "ordinal": ordinal},
                }
            ],
        }

    def plan(requested):
        response = client.post(
            "/api/broker-months/preview", files=files, data={"intent": json.dumps(requested)}
        )
        assert response.status_code == 200, response.text
        return response.json()

    def save(requested, reviewed, request_id):
        return client.post(
            "/api/broker-months/apply",
            files=files,
            data={
                "confirmation": json.dumps(
                    {
                        **requested,
                        "request_id": request_id,
                        "confirmation_digest": reviewed["confirmation_digest"],
                    }
                )
            },
        )

    first = intent(0)
    (proposal,) = plan(first)["decisions"]
    assert proposal["blockers"] == ["owner_cash_claims_missing"]
    with database.session_factory() as session:
        claim = attest(session, OwnerFlowIntent.model_validate(proposal["owner_flow_intent"]))
    first["money_decisions"][0]["owner_flow_intent"] = claim.model_dump(mode="json")
    assert save(first, plan(first), "explicit-source-review").status_code == 200
    automatic = intent(1)
    reviewed = plan(automatic)
    assert reviewed["can_apply"], reviewed["blockers"]
    assert reviewed["decisions"][0]["funding_source_automatic"] is True
    assert (
        reviewed["decisions"][0]["owner_flow_intent"]["claims"]["reference"]
        == "explicit-source-review"
    )
    assert save(automatic, reviewed, "recurring-source").status_code == 200
    assert save(automatic, reviewed, "recurring-source").json()["duplicate"]
    assert client.get("/api/broker-months/recurring-source").json()["targets"][0]["effective"]
    assert plan(intent(2))["decisions"][0]["blockers"] == ["owner_cash_claims_missing"]

    with database.session_factory() as session:
        transfer = create_external_transfer_link(session, transfer_key="synthetic-bank-statement")
        for account_id, direction, kind in (
            (bank_id, "withdrawal", "external_withdrawal"),
            (section["account_id"], "contribution", "external_contribution"),
        ):
            leg = create_external_flow(
                session,
                reporting_month_id=section["reporting_month_id"],
                account_id=account_id,
                event_date=date(2030, 1, 20),
                boundary_amount="7.00",
                direction=direction,
                kind=kind,
                scope_membership="stable_in_scope",
                transfer_link_id=transfer.id,
                source="synthetic-statement",
            )
        assert (
            classify_external_flow(session, leg.id, scope="portfolio").value == "internal_transfer"
        )
    internal = intent(3)
    review = plan(internal)
    assert {"tracked_funding_source_requires_transfer", "legacy_flow_or_transfer_overlap"} <= set(
        review["blockers"]
    )
    assert save(internal, review, "prohibited-second-leg").status_code == 409
    with database.session_factory() as session:
        assert count(session, HistoricalOwnerFlow) == 2
        assert count(session, InvestmentCashFlow) == 0
        assert count(session, ExternalFlow) == 2


def test_recurring_cross_month(database):
    from test_statement_import_historical_owner_flows import attest, section_cash_xml
    from test_statement_import_mybroker_metadata import section_apply, section_preview

    from hermes_finance.domain.historical_owner_flows import OwnerFlowIntent
    from hermes_finance.services.reporting_months import create_reporting_month

    with database.session_factory() as session:
        month2 = create_reporting_month(
            session, year=2030, month=2, snapshot_date=date(2030, 2, 28)
        ).id
    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    root = ET.fromstring(section_cash_xml())
    root.find(".//{MyBroker}comment").set(
        "comment", "из АО Synthetic bank со счёта 00000000000000000001"
    )
    root.find(".//{MyBroker}Details[@active_name='RUB']").set("real_rest", "412.34")
    second = ET.tostring(root).replace(b"2030-01-", b"2030-02-").replace(b".01.2030", b".02.2030")
    for name in ("Trades3", "Trades4"):
        report = root.find(f"{{MyBroker}}{name}/{{MyBroker}}Report")
        for child in list(report):
            report.remove(child)
    first = ET.tostring(root)
    original1 = _broker_month_apply(
        client, scope, _broker_month_preview(client, scope, first), first
    )
    assert original1.is_success, original1.text
    files1 = {"file": (FILENAME, first, "application/xml")}
    requested = {
        "contract_version": "broker_money_v2",
        **scope,
        "base_request_id": "synthetic-batch",
        "money_decisions": [
            {
                "role": "account_funding",
                "seed": {"import_id": original1.json()["import_id"], "ordinal": 0},
            }
        ],
    }

    def preview(files, request):
        r = client.post(
            "/api/broker-months/preview", files=files, data={"intent": json.dumps(request)}
        )
        assert r.is_success, r.text
        return r.json()

    def apply(files, request, plan, key):
        r = client.post(
            "/api/broker-months/apply",
            files=files,
            data={
                "confirmation": json.dumps(
                    {
                        **request,
                        "request_id": key,
                        "confirmation_digest": plan["confirmation_digest"],
                    }
                )
            },
        )
        assert r.is_success, r.text
        return r.json()

    (prior,) = preview(files1, requested)["decisions"]
    assert prior["blockers"] == ["owner_cash_claims_missing"]
    with database.session_factory() as session:
        claim = attest(session, OwnerFlowIntent.model_validate(prior["owner_flow_intent"]))
    requested["money_decisions"][0]["owner_flow_intent"] = claim.model_dump(mode="json")
    apply(files1, requested, preview(files1, requested), "prior-review")

    name = FILENAME.replace("01.01.30-31.01.30", "01.02.30-28.02.30")
    scope2 = {**scope, "reporting_month_id": month2}
    original2 = _broker_month_apply(
        client,
        scope2,
        _broker_month_preview(client, scope2, second, filename=name),
        second,
        request_id="feb-base",
        filename=name,
    )
    assert original2.is_success, original2.text
    sections = {
        "contract_version": "mybroker-section-disposition-v1",
        **scope2,
        "base_request_id": "feb-base",
        "import_id": original2.json()["import_id"],
        "sections": [{"section": "4_Transfers"}, {"section": "5_UFSR"}],
    }
    approval = section_preview(client, sections, second, filename=name).json()
    assert approval["can_apply"], approval
    saved_sections = section_apply(
        client, sections, second, approval, request_id="feb-sections", filename=name
    )
    assert saved_sections.is_success, saved_sections.text
    requested2 = {
        **requested,
        **scope2,
        "base_request_id": "feb-base",
        "money_decisions": [
            {
                "role": "account_funding",
                "seed": {"import_id": original2.json()["import_id"], "ordinal": 0},
            }
        ],
    }
    files2 = {"file": (name, second, "application/xml")}
    second_plan = preview(files2, requested2)
    assert second_plan["can_apply"], second_plan["blockers"]
    reviewed = second_plan["decisions"][0]
    assert reviewed["funding_source_automatic"]
    assert reviewed["owner_flow_intent"]["evidence_version"] == "h2-a1-owner-rub-v3"
    assert apply(files2, requested2, second_plan, "feb-funding")["targets"][0]["effective"]
    assert client.get("/api/broker-months/prior-review").json()["targets"][0]["effective"]
