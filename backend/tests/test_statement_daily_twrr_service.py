"""End-of-day estimates are distinct from the evidence for exact TWRR."""

import json
from collections import Counter
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_portfolio_dietz_service import END, NAMES, START, _proof, save_joint_month
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_preflight import snapshot

from hermes_finance.domain.daily_twrr import daily_twrr
from hermes_finance.main import create_app
from hermes_finance.services import asset_result
from hermes_finance.services import statement_daily_twrr as service
from hermes_finance.services.portfolio_dietz import _Incomplete
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.statement_closes import ClosePrices, statement_close

MID = date(2030, 1, 15)
ISIN = "RU0000000001"


@pytest.mark.parametrize(
    ("closing", "flow", "key", "reason"),
    [
        (0, 0, "xirr_period", "not_computable_xirr_no_valid_root"),
        (100, -500, "modified_dietz", "non_positive_dietz_denominator"),
    ],
)
def test_calendar_preserves_independent_rate_reasons(monkeypatch, closing, flow, key, reason):
    from hermes_finance.services import statement_period as periods

    first = date(2030, 1, 1)
    part = SimpleNamespace(
        start=START,
        end=END,
        opening=(100, {}, 100),
        closing=(closing, {}, closing),
        at=lambda d: (closing if d == END else 100, {}),
    )
    legs = [(first, flow, "confirmed")] if flow else []
    monkeypatch.setattr(service, "_check_scope", lambda *_: None)
    monkeypatch.setattr(periods, "_marks", lambda *_: ({}, {}))
    monkeypatch.setattr(
        periods, "_series", lambda *_: ({"a": [part]}, legs, 0, {first} if flow else set())
    )
    result = service.statement_daily_twrr(
        SimpleNamespace(info={}), {"a": 1}, START, END, ClosePrices(), calendar=True
    )
    assert result["status"] == "estimated" and result["value"] is not None
    assert result[key] is None and reason in result["warnings"]


def test_chain_on_dates_of_signed_flows_including_last_day():
    # Unit prices 1 -> 1.10 -> 1.32. Buy 50 units on day 15, withdraw 25 at close.
    flows = [(MID, 5000), (END, -3300), (MID, 500)]
    assert daily_twrr(START, END, 10000, 16500, flows, {MID: 16500}) == Decimal("0.32")
    assert daily_twrr(START, END, 10000, 10000, [], {}) == 0
    assert daily_twrr(START, END, 100, 0, [(END, -100)], {}) == 0
    assert daily_twrr(START, END, 100, 0, [], {}) == -1


@pytest.mark.parametrize(
    "opening,flows,closes",
    [
        (0, [], {}),
        (100, [(START, 10)], {}),
        (100, [(MID, 1)], {}),
        (100, [(MID, 20), (MID, -20)], {}),
        (100, [(MID, -100)], {MID: 0}),
        (100, [(MID, 1)], {MID: -1}),
        (100, [(END, 101)], {}),
    ],
)
def test_no_unknown_marks_zero_base_or_outside_flows(opening, flows, closes):
    assert daily_twrr(START, END, opening, 100, flows, closes) is None


def _book(**changes):
    row = dict(day=str(MID), isin=ISIN, kind="bond", clean_rub="100.002", accrued_rub="0.002")
    row.update(changes)
    return ClosePrices(
        json.dumps(dict(version="settled_closes_rub_v1", source="synthetic", quotes=[row])).encode()
    )


def _view():
    return dict(
        document=dict(
            covered_from="2030-01-01",
            covered_to=str(END),
            rub_money=[dict(currency="RUB", beginning_amount="100.00", ending_amount="101.03")],
            money=[
                dict(currency="RUB", amount="1.00", date=str(MID)),
                dict(currency="RUB", amount="0.03", date=str(END)),
            ],
            positions=[dict(isin=ISIN, beginning_actual_quantity="1", actual_quantity="5")],
            trades=[
                dict(
                    state=state,
                    repo_observed=False,
                    depo_settlement_date=delivery,
                    core=dict(isin=ISIN, quantity=str(n)),
                )
                for state, delivery, n in (
                    ("settled", str(MID), 1),
                    ("settled", "2030-01-16", 3),
                    ("pending", "2030-02-01", 6),
                )
            ],
        ),
        proposals=[dict(isin=ISIN, instrument_type="bond")],
    )


def test_accrued_and_clean_are_rounded_once_after_actual_delivery_and_with_cash():
    assert statement_close(_view(), START, END, MID, _book().index()) == 30101


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"accrued_rub": None}, "incompatible_basis"),
        ({"kind": "stock"}, "incompatible_basis"),
        ({"day": "2030-01-14"}, "missing_price"),
        ({"clean_rub": "0"}, "incompatible_basis"),
    ],
)
def test_reject_wrong_basis_or_date(changes, reason):
    with pytest.raises(_Incomplete, match=reason):
        statement_close(_view(), START, END, MID, _book(**changes).index())


def test_reconcile_all_settlements_and_cash_no_replacement_by_zero():
    view = _view()
    view["document"]["trades"].pop(1)
    with pytest.raises(_Incomplete, match="incomplete_holdings"):
        statement_close(view, START, END, MID, _book().index())
    view = _view()
    view["document"]["money"].pop()
    with pytest.raises(_Incomplete, match="missing_cash"):
        statement_close(view, START, END, MID, _book().index())
    obj = json.loads(_book().raw)
    obj["quotes"] *= 2
    with pytest.raises(_Incomplete, match="invalid_prices"):
        ClosePrices(json.dumps(obj).encode()).index()
    with pytest.raises(_Incomplete, match="invalid_prices"):
        _book(day=1894665600).index()
    with pytest.raises(_Incomplete, match="invalid_prices"):
        ClosePrices(_book().raw.replace(b'"quotes":', b'"quotes": [], "quotes":')).index()


@pytest.mark.parametrize(
    "start_second,included,ok",
    [
        (date(2030, 1, 16), True, True),
        (date(2030, 1, 17), True, False),
        (date(2030, 1, 15), True, False),
        (date(2030, 1, 16), False, False),
    ],
)
def test_daily_scope_uses_whole_membership_history(monkeypatch, start_second, included, ok):
    rows = [
        service.Membership(
            account_id=1, effective_from=START, effective_to=MID, include_in_returns=True
        ),
        service.Membership(
            account_id=1, effective_from=start_second, effective_to=END, include_in_returns=included
        ),
    ]
    session = SimpleNamespace(info={}, scalars=lambda q: rows)
    monkeypatch.setattr(service, "_performance_currency", lambda s: ("RUB", set()))
    monkeypatch.setattr(service.proofs, "read_reports", lambda *a, **kw: [])
    result = service.statement_daily_twrr(session, {"a": 1}, START, END, ClosePrices())
    assert result["reason"] == ("statement_month_missing" if ok else "statement_scope_ambiguous")


def test_real_saved_report_has_no_authority_to_create_exact_points(database, monkeypatch):
    save_joint_month(database, monkeypatch)
    before = snapshot(database)
    with database.session_factory() as session, source_read_snapshot(session):
        plans = [p for _, p in service.proofs._report_rows(session)]
        accounts = {p["native_account"]: i + 1 for i, p in enumerate(plans)}
        result = service.statement_daily_twrr(session, accounts, START, END, ClosePrices())
        assert result["account_count"] == 2 and result["flow_dates"]
        assert result["reason"] in {"twrr_base", "missing_price", "incomplete_holdings"}
        assert result["value"] is None
    assert snapshot(database) == before


def test_calendar_reuses_inputs_but_rechecks_each_window_and_next_read(database, monkeypatch):
    import test_portfolio_dietz_service as joint
    from test_investment_review_service import _second_account

    from hermes_finance.services import statement_calendar as calendar
    from hermes_finance.services import statement_period as periods

    end = date(2030, 11, 30)
    boundary = date(2030, 10, 31)
    with database.session_factory() as session:
        _second_account(session)
    # Extend the synthetic joint report so every monthly window clips the
    # same two statements. Both still contain their original January trades.
    monkeypatch.setattr(joint, "END", end)
    monkeypatch.setattr(joint, "FILENAME", joint.FILENAME.replace("31.01.30", "30.11.30"))
    save_joint_month(database, monkeypatch)
    reads = Counter()

    def trace(module, name):
        original = getattr(module, name)

        def counted(*args, **kwargs):
            reads[name] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, counted)

    trace(service, "_scope_history")
    trace(periods, "_proof_index")
    trace(periods, "_check_transfers")
    trace(ClosePrices, "index")
    prices = _book(
        day=str(boundary), isin=joint.ISIN, kind="stock", clean_rub="100", accrued_rub=None
    )

    def read(session, book):
        groups = calendar.read_calendar(session, end, book)["groups"]
        return {tuple(g["account_ids"]): [r["estimate"] for r in g["rows"]] for g in groups}

    with database.session_factory() as session:
        with source_read_snapshot(session):
            missing = read(session, ClosePrices())
            assert sum(map(len, missing.values())) == 48
            assert missing[1, 2][-1]["reason"] == "missing_price"
            assert reads == {
                "_scope_history": 3,
                "_proof_index": 1,
                "_check_transfers": 1,
                "index": 1,
            }
            # A distinct price book in the very same read has its own index.
            priced = read(session, prices)
            assert reads["index"] == 2 and reads["_proof_index"] == 1
            assert priced[1, 2][-1]["pnl_kopecks"] == "20000"
            assert priced[1, 2][-1]["status"] == "estimated"
            assert priced[1, 2][-1]["flow_dates"] == []
            assert priced[1, 2][0]["flow_dates"] == ["2030-01-17"]
        session.add(
            service.Membership(account_id=1, effective_from=boundary, include_in_returns=True)
        )
        session.commit()
        changed = read(session, prices)
        assert reads["_scope_history"] == 6 and reads["_proof_index"] == 2
        for scope in ((1,), (1, 2)):
            assert changed[scope][0]["reason"] == "statement_scope_ambiguous"
            assert changed[scope][-1] == priced[scope][-1]
        assert changed[(2,)] == priced[(2,)]


def test_redemptions_are_scoped_to_native_link_and_snapshot(database, monkeypatch):
    from hermes_finance.services import source_instrument_returns, statement_period

    reads = []

    def read(session, *, source_account, **kwargs):
        reads.append(source_account)
        link = {"status": "linked", "financial_account_id": 1}
        return SimpleNamespace(account_link=link, instruments=[])

    monkeypatch.setattr(source_instrument_returns, "read_instrument_returns", read)
    with database.session_factory() as session:
        with source_read_snapshot(session):
            events = statement_period._redemptions(session, "a", 1)
            events.append((MID, ISIN, -1, 100))
            assert not statement_period._redemptions(session, "a", 1)
            assert reads == ["a"]
            with pytest.raises(_Incomplete, match="statement_scope_ambiguous"):
                statement_period._redemptions(session, "a", 2)
            assert not statement_period._redemptions(session, "b", 1)
            assert reads == ["a", "a", "b"]
        with source_read_snapshot(session):
            assert not statement_period._redemptions(session, "a", 1)
            assert reads == ["a", "a", "b", "a"]


def test_daily_account_and_portfolio_need_same_members_and_closes(database, monkeypatch):
    accounts = {name + "-000": i + 1 for i, name in enumerate(NAMES)}
    plans = [
        dict(
            native_account=name,
            intake_id=i,
            source_account=NAMES[i],
            source_sha256=str(i),
            batch_id="a",
            batch_digest="b",
            batch_accounts=NAMES,
        )
        for i, name in enumerate(accounts)
    ]
    reports = [_proof(0, 10000, 12000, (15, 1000), (15, 500)), _proof(1, 10000, 11000)]
    reports[1]["interval"]["reason_codes"] = ["source_control_mismatch"]
    monkeypatch.setattr(service.proofs, "read_reports", lambda *a, **kw: reports)
    monkeypatch.setattr(
        service.proofs,
        "_report_rows",
        lambda s: [(SimpleNamespace(id=i), p) for i, p in enumerate(plans)],
    )

    def statement(session, plan, schedule):
        view = _view()
        if schedule:
            view["document"]["positions"] = []
            view["document"]["trades"] = []
        return view, 500 if schedule else 0

    monkeypatch.setattr(service, "_statement", statement)
    with database.session_factory() as session:

        def read(a=accounts, prices=ClosePrices()):
            return service.statement_daily_twrr(session, a, START, END, prices)

        one = read({plans[1]["native_account"]: 2})
        assert one["value"] == "0.1" and one["status"] == "estimated" and not one["flow_dates"]
        missing = read()
        assert missing["value"] is None and missing["reason"] == "missing_price"
        assert (missing["missing_account_id"], missing["missing_date"]) == (2, str(MID))
        result = read(prices=_book())
        assert result["warnings"] == ["source_control_mismatch"]
        assert result["flow_dates"] == result["priced_dates"] == [str(MID)]
        assert result["net_funding_kopecks"] == "1000" and result["gifts_kopecks"] == "500"
        expected = Decimal(40201 - 1500) / 20000 * 23000 / 40201 - 1
        assert abs(Decimal(result["value"]) - expected) < Decimal("1e-26")
        assert read({**accounts, "third": 3})["reason"] == "statement_scope_ambiguous"
        reports[1]["status"] = "stale"
        assert read(prices=_book())["reason"] == "investment_proof_stale"


def test_proven_broker_transfer_only_cancels_in_joint_scope(monkeypatch):
    accounts = {name + "-000": i + 1 for i, name in enumerate(NAMES)}
    plans = [dict(native_account=n, intake_id=i) for i, n in enumerate(accounts)]
    pair = [
        SimpleNamespace(
            operation="internal transfer",
            narrative="со счета 1234567-000 на счет 7654321-000",
            classification=kind,
            date=MID,
            amount_kopecks=value,
            status="confirmed",
            intake_id=i,
        )
        for i, (kind, value) in enumerate([("external_withdrawal", -30), ("external_deposit", 30)])
    ]
    reports = [_proof(0, 100, 80, (15, -30)), _proof(1, 200, 230, (15, 30))]
    monkeypatch.setattr(
        service,
        "_selected",
        lambda s, acc, *args: [
            (p, r["interval"])
            for p, r in zip(plans, reports, strict=True)
            if p["native_account"] in acc
        ],
    )
    monkeypatch.setattr(service, "_statement", lambda *args: (_view(), 0))

    def read(scope):
        return service.statement_daily_twrr(
            SimpleNamespace(scalars=lambda _: pair), scope, START, END, ClosePrices()
        )

    result = read(accounts)
    assert result["flow_dates"] == [] and result["net_funding_kopecks"] == "0"
    assert abs(Decimal(result["value"]) - Decimal(1) / 30) < Decimal("1e-26")
    assert read({plans[0]["native_account"]: 1})["flow_dates"] == [str(MID)]
    pair.pop()
    assert read(accounts)["reason"] == "overall_internal_transfer_unproven"


def test_optional_quote_changes_invalidate_the_asset_result_only(database, monkeypatch, tmp_path):
    calls = []

    def track(session, **kwargs):
        calls.append(kwargs["prices"].raw)
        return original(session, **kwargs)

    from hermes_finance.api import asset_result as api

    original = asset_result.read_asset_result
    monkeypatch.setattr(api, "read_asset_result", track)
    app = create_app(database)
    path = tmp_path / "closes.json"
    app.state.daily_close_prices_path = path
    with TestClient(app) as client:

        def get():
            response = client.get("/api/returns/asset-result", params={"start": START, "end": END})
            assert response.status_code == 200
            assert response.json()["performance"]["daily_twrr"] is None

        get()
        path.write_bytes(_book().raw)
        get()
        path.write_bytes(_book(clean_rub="200.002").raw)
        get()
    assert calls == [None, _book().raw, _book(clean_rub="200.002").raw]


def test_statement_exact_confirmation_scope_and_revocation(database, monkeypatch):
    from hermes_finance.services import statement_calendar as calendar
    from hermes_finance.services import statement_exact as exact

    native, aid = "sample", 12
    doc = dict(
        covered_from="2030-01-01",
        covered_to="2030-01-31",
        document_sha256="c" * 64,
        endpoint_basis={"beginning_value": "previous_day_eod", "ending_value": "covered_to_eod"},
        endpoint_blockers=[],
        endpoint_conflicts=[],
        money=[dict(date="2030-01-10", amount="1", currency="RUB")],
        rub_money=[
            dict(currency="RUB", beginning_amount="100", ending_amount="101", source_account=native)
        ],
        positions=[],
        trades=[],
    )
    label = dict(
        classification="coupon", origin="default_rule", date=MID, amount_kopecks=100, currency="RUB"
    )
    view = dict(
        document_sha256=doc["document_sha256"],
        manifest_digest="f" * 64,
        document=doc,
        money_classifications=[label],
    )
    original = SimpleNamespace(covered_from=doc["covered_from"], covered_to=doc["covered_to"])
    inputs = [(original, view, None)]
    accounts = {native: aid}
    events = []
    monkeypatch.setattr(calendar, "_selections", lambda *_: [("sample", accounts)])
    monkeypatch.setattr(exact, "_check_scope", lambda *_: None)
    monkeypatch.setattr(exact, "_source_read_inputs", lambda *_: (inputs, {native}))
    history = SimpleNamespace(
        at=lambda d: (10000 if d == START else 10100, {}),
        start=START,
        end=END,
        opening=(10000, {}, 10000),
        closing=(10100, {}, 10100),
    )
    marks = {START: [history.opening], END: [history.closing]}
    monkeypatch.setattr(exact, "_marks", lambda *_: (marks, {}))
    monkeypatch.setattr(exact, "_series", lambda *_: ({native: [history]}, events, 0, set()))
    monkeypatch.setattr(
        calendar,
        "statement_daily_twrr",
        lambda *a, **kw: dict(
            method="daily_twrr",
            status="estimated",
            value="0.01",
            reason=None,
            warnings=[],
            account_count=1,
            account_ids=[aid],
            flow_dates=[],
            priced_dates=[],
            missing_date=None,
            missing_account_id=None,
            opening_kopecks="10000",
            closing_kopecks="10100",
            net_funding_kopecks="0",
            gifts_kopecks="0",
            pnl_kopecks="100",
        ),
    )
    app = create_app(database)
    path = database.database_path.with_suffix(".statement-coverage.json")

    def confirm():
        path.write_text(
            json.dumps(
                dict(
                    version="statement_coverage_v1",
                    continuous_no_external_flows=[exact.evidence_key(native, aid, [view])],
                )
            )
        )

    with TestClient(app) as client:

        def read():
            response = client.get("/api/returns/statement-periods", params={"end": END})
            assert response.status_code == 200
            item = response.json()["groups"][0]["rows"][-1]
            assert item["estimate"]["value"] == "0.01"
            return item["exact_twrr"]

        assert read() is None
        confirm()
        assert Decimal(read()["value"]) == Decimal("0.01")
        # Neither a cached chart nor a corrupt file may retain the figure.
        path.write_text("{}")
        assert read() is None
        path.write_text("[]")
        assert read() is None
        confirm()
        path.unlink()
        assert read() is None
    with database.session_factory() as session:

        def months():
            return exact.verified_months(session, accounts, list(calendar.windows(END)), keys)

        keys = [exact.evidence_key(native, aid, [view])]
        assert months()
        # Same balances and quantities, different total on the next opening.
        marks[END].append((10100, {}, 10200))
        assert not months()
        history.closing = marks[END].pop()
        assert not months()
        history.closing = marks[END][0]
        assert months()
        doc["warnings"] = ["period_inferred_from_content"]
        assert not months()
        doc.pop("warnings")
        doc["money"][0]["source_account"] = "another"
        assert not months()
        doc["money"][0]["source_account"] = native
        reports = []
        monkeypatch.setattr(
            exact.proofs,
            "_report_rows",
            lambda *_: [
                (SimpleNamespace(id=2), dict(native_account=native, source_sha256="b" * 64))
            ],
        )
        monkeypatch.setattr(exact.proofs, "read_reports", lambda *a, **kw: reports)
        rec = dict(pdf_closing_delta_kopecks="-1", pdf_pnl_delta_kopecks="-1")
        reports.append(
            dict(
                proof_id=2,
                status="current",
                pdf_sha256="d" * 64,
                interval=dict(
                    opening_date=str(START),
                    closing_date=str(END),
                    closing_kopecks="10100",
                    reconciliation=rec,
                ),
            )
        )
        assert not months()
        priority = exact.xml_priority_key(session, native, START, END, keys[0])
        keys.append("xml:" + priority)
        assert (
            exact.exact_return(months(), START, END, {})["basis"]
            == "statement_no_external_flows_xml"
        )
        rec.update(pdf_closing_delta_kopecks="-2", pdf_pnl_delta_kopecks="-2")
        assert not months()
        rec.update(pdf_closing_delta_kopecks="-1")
        assert not months()
        rec.update(pdf_pnl_delta_kopecks="-1")
        reports[0]["pdf_sha256"] = "e" * 64
        assert not months()
        reports.clear()
        assert not exact.verified_months(
            session, {native: aid, "second": 13}, list(calendar.windows(END)), keys
        )
        assert not exact.verified_months(session, {native: 99}, list(calendar.windows(END)), keys)
        events.extend([(MID, 100, "confirmed"), (MID, -100, "confirmed")])
        assert not months()
        events.clear()
        inputs.append(inputs[0])
        assert not months()
        inputs.pop()
        doc["endpoint_blockers"].append("basis")
        assert not months()
        doc["endpoint_blockers"].clear()
        doc["rub_money"][0]["ending_amount"] = "102"
        assert not months()
        doc["rub_money"][0]["ending_amount"] = "101"
        label["classification"] = "external_deposit"
        assert not months()
        keys = [exact.evidence_key(native, aid, [view])]
        assert not months()
        label["classification"] = "unknown"
        keys = [exact.evidence_key(native, aid, [view])]
        evidence = []
        monkeypatch.setattr(exact, "_redemptions", lambda *a: evidence)
        assert not months()
        evidence.append((date(2030, 1, 10), "issue", -1, 100))
        assert months()
        evidence.append(evidence[0])
        assert not months()
        label["origin"] = "user_choice"
        keys = [exact.evidence_key(native, aid, [view])]
        assert not months()


def test_exact_chain_rechecks_contiguity_actual_boundaries_and_zero():
    from hermes_finance.services.statement_exact import exact_return

    last = date(2030, 2, 28)
    a = (100, {}, 100)
    b = (125, {}, 125)
    chain = {(START, END): (a, b, False), (END, last): (b, a, False)}
    assert exact_return(chain, START, last, {}) == dict(
        basis="statement_no_external_flows", value="0"
    )
    assert exact_return(chain, START, last, {"closing_kopecks": "101"}) is None
    assert exact_return(chain, START, last, {"flow_dates": [str(MID)]}) is None
    assert exact_return(chain, START, last, {"gifts_kopecks": "10"}) is None
    assert exact_return(chain, START, last, {"reason": "missing_price"}) is not None
    assert exact_return(chain, START, last, {"reason": "incompatible_basis"}) is None
    chain[END, last] = (b, a, True)
    assert exact_return(chain, START, last, {})["basis"] == "statement_no_external_flows_xml"
    chain[END, last] = ((120, {"stock": 1}, 125), a, False)
    assert exact_return(chain, START, last, {}) is None
    chain.pop((END, last))
    assert exact_return(chain, START, last, {}) is None


def test_calendar_and_explicit_missing_quote_request(database, monkeypatch, tmp_path):
    from hermes_finance.api import market_data
    from hermes_finance.services import statement_calendar as calendar

    app = create_app(database)
    path = tmp_path / "closes.json"
    app.state.daily_close_prices_path = path
    before = snapshot(database)
    url = "/api/returns/statement-periods"
    monkeypatch.setattr(market_data, "read_t_invest_token", lambda settings: None)
    with TestClient(app) as client:
        read = client.get(url, params={"end": END})
        assert read.json() == {"end": str(END), "groups": []}
        assert "no-store" in read.headers["cache-control"]
        assert client.get(url, params=[("end", END), ("end", END)]).status_code == 422
        assert client.get(url, params={"end": MID}).status_code == 422

        def post(day):
            return client.post(url + "/quotes", json={"end": str(day)})

        assert post(MID).status_code == 422
        assert post(END).json() == dict(added=0, existing=0, missing=0)
        monkeypatch.setattr(calendar, "quote_needs", lambda *_: {(MID, ISIN)})
        assert post(END).status_code == 409 and not path.exists()
        path.write_bytes(_book().raw)
        assert post(END).json() == dict(added=0, existing=1, missing=0)
        path.write_bytes(b"[]")
        assert post(END).status_code == 409 and path.read_bytes() == b"[]"
    assert snapshot(database) == before


def test_multi_month_boundary_uses_delivered_units_and_one_shared_value(database, monkeypatch):
    from hermes_finance.services import statement_period as periods
    from hermes_finance.services.statement_calendar import windows

    feb = date(2030, 2, 28)
    assert list(windows(feb)) == [
        ("year", START, feb),
        ("quarter", START, feb),
        ("month", START, END),
        ("month", END, feb),
    ]
    proof = _proof(0, 10000, 13500, (15, 1500))
    interval = proof["interval"]
    interval.update(
        closing_date=str(feb), analytical_closing_adjustment_kopecks="50", pnl={"value": "2050"}
    )
    plan = dict(
        source_account="a",
        native_account="a",
        intake_id=3,
        source_sha256="x",
        batch_id="y",
        account_adjustments={"trade": "broker_fee_excluded"},
    )
    doc = dict(
        covered_from="2030-01-01",
        covered_to=str(feb),
        rub_money=[dict(currency="RUB", beginning_amount="100", ending_amount="135")],
        positions=[],
        trades=[],
        money=[
            dict(date=str(d), currency="RUB", amount=v)
            for d, v in [(MID, "15"), (END, "10"), (feb, "10.50"), (feb, "-0.50")]
        ],
    )
    monkeypatch.setattr(periods, "_batches", lambda *_: [([plan], {"a": interval}, set())])

    def statement(_s, _p, _schedule, *, promo):
        promo.append((MID, 1500))
        return {"document": doc}, 1500

    monkeypatch.setattr(service, "_statement", statement)
    monkeypatch.setattr(periods, "_marks", lambda *_: ({}, {}))
    with database.session_factory() as session:

        def read(left, right):
            return periods.statement_period(session, {"a": 1}, left, right, ClosePrices(), {})

        a, b, total = read(START, END), read(END, feb), read(START, feb)
        assert a["closing_kopecks"] == b["opening_kopecks"] == "12500"
        assert a["gifts_kopecks"] == total["gifts_kopecks"] == "1500"
        assert b["gifts_kopecks"] == total["net_funding_kopecks"] == "0"
        # Only the new month has a fee. The 10.50 credit less 0.50 is
        # already in the closing balance; neither is a personal deposit.
        assert b["net_funding_kopecks"] == "0" and not b["flow_dates"]
        assert b["closing_kopecks"] == "13500" and b["pnl_kopecks"] == "1000"
        assert a["pnl_kopecks"] == "1000"
        assert total["pnl_kopecks"] == "2000"
        assert total["xirr_period"] and total["modified_dietz"]
        assert abs(
            (1 + Decimal(a["value"])) * (1 + Decimal(b["value"])) - 1 - Decimal(total["value"])
        ) < Decimal("1e-25")
        # Prices on flow dates only affect the linked estimate. A price
        # gap on a non-flow month end cannot hide the direct rate.
        doc["positions"] = [
            dict(
                isin=ISIN,
                beginning_actual_quantity="1",
                actual_quantity="1",
                beginning_value="100",
                ending_value="100",
            )
        ]
        doc["rub_money"][0].update(beginning_amount="0", ending_amount="35")
        partial = service.statement_daily_twrr(
            session, {"a": 1}, START, feb, ClosePrices(), calendar=True
        )
        assert partial["reason"] == "missing_price" and partial["value"] is None
        assert (
            partial["pnl_kopecks"] == "2000"
            and partial["modified_dietz"] == total["modified_dietz"]
        )
        assert partial["xirr_period"] == total["xirr_period"]
        restored = service.statement_daily_twrr(
            session, {"a": 1}, START, feb, _book(clean_rub="100", accrued_rub="0"), calendar=True
        )
        assert restored["value"] == total["value"]
        plan["account_adjustments"] = {"promo": "broker_promo_gift_excluded"}
        with pytest.raises(_Incomplete, match="incompatible_basis"):
            read(START, feb)
        plan["account_adjustments"] = {"trade": "broker_fee_excluded"}
        doc["money"].pop()
        with pytest.raises(_Incomplete, match="missing_cash"):
            read(START, feb)


def test_ledger_requires_confirmed_repo_and_redemption(monkeypatch):
    from hermes_finance.services import statement_period as periods

    view = _view()
    doc = view["document"]
    doc["positions"][0].update(beginning_value="100", ending_value="500")
    for no, t in enumerate(doc["trades"]):
        t.update(ordinal=no, settlement_date=t["depo_settlement_date"])
        t["core"]["currency"] = "RUB"
    doc["trades"][0]["repo_observed"] = True

    def read():
        return periods.ledger(None, view, "a", 1, 20000, 60103)

    monkeypatch.setattr(periods, "repo_identities", lambda *_: set())
    with pytest.raises(_Incomplete, match="incomplete_holdings"):
        read()
    monkeypatch.setattr(periods, "repo_identities", lambda *_: {0})
    assert read().at(MID) == (10100, {ISIN: 2})
    doc["trades"][1]["core"]["quantity"] = "4"
    monkeypatch.setattr(periods, "_redemptions", lambda *_: [(END, ISIN, -1, 4)])
    with pytest.raises(_Incomplete, match="incomplete_holdings"):
        read()
    monkeypatch.setattr(periods, "_redemptions", lambda *_: [(END, ISIN, -1, 3)])
    assert read().at(END) == (10103, {ISIN: 5})
