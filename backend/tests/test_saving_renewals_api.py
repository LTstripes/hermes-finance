"""Renewal evidence uses only synthetic statement rows, never writes a cash flow."""

import json
from datetime import date
from hashlib import sha256

import pytest
from _migration_helpers import run_alembic
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_alfa_savings_api import INTEREST, SOURCE_A, SOURCE_B
from test_spending_diary import bank_row, csv_file, upload
from test_spending_diary import db as db

from hermes_finance.main import create_app
from hermes_finance.persistence import (
    AlfaSavingsLink,
    DepositSnapshot,
    IncomeEntry,
    ReportingMonth,
    SavingContract,
    SavingRenewal,
    SpendingOperation,
)
from hermes_finance.services.accounts import create_account
from hermes_finance.services.deposits import create_deposit_snapshot
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.saving_contracts import SavingChange, SavingTerms, save_contract

ROOT = "/api/owner-reference/renewals/"
TRANSIT = "7" * 20
NEW = "5" * 20
OPENING = "Открытие депозита №REF-A от 01052030 Клиент №SYNTH на 45 дней"
PAYOUT = "Выплата проц по деп.№ REF-B от 01.03.2030;Проц ставка 12.25"


def _credit(day, amount, merchant, number=TRANSIT, **kwargs):
    return bank_row(
        **(
            dict(
                operationDate=day,
                transactionDate=day,
                accountNumber=number,
                type="Пополнение",
                category="Пополнения",
                amount=amount,
                merchant=merchant,
            )
            | kwargs
        )
    )


def _bank(session, *, extra=(), card=TRANSIT):
    earlier = csv_file(
        _credit("30.04.2030", "1000", "Возврат тела вклада"),
        _credit("30.04.2030", "5.76", PAYOUT),
        _credit("30.04.2030", "6", "Возврат тела вклада", status="В обработке"),
        *extra,
    )
    later = csv_file(
        _credit("01.05.2030", "1040.67", OPENING, NEW),
        _credit(
            "01.05.2030",
            "1040.67",
            "Перевод",
            card,
            category="Между своими счетами",
            type="Списание",
        ),
    )
    for month, rows in [("2030-04", earlier), ("2030-05", later)]:
        upload(session, rows, month=month)
    session.commit()


def _seed(session):
    old = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    month = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 31))
    ids = []
    for n in (1, 2, 3, 4):
        name = f"Учебный вклад {n}"
        savings = n in (3, 4)
        account = create_account(
            session, name=name, account_type="savings" if savings else "deposit"
        )
        ids.append(account.id)
        if n == 4:
            continue
        create_deposit_snapshot(
            session,
            reporting_month_id=old.id,
            account_id=account.id,
            name=name,
            deposit_type=account.account_type,
            balance="1000",
            annual_rate="12.25",
            actual_interest_received="5.76",
        )
        session.commit()
        save_contract(
            session,
            account.id,
            SavingChange(
                confirmed=True,
                terms=SavingTerms(
                    effective_on=date(2030, 3, 1),
                    start_date=date(2030, 3, 1),
                    term_kind="open" if savings else "fixed",
                    end_date=None
                    if savings
                    else date(2030, 4, 30)
                    if n == 1
                    else date(2030, 5, 27),
                    rate_bps=1225,
                ),
            ),
        )
    old.status = "closed"
    session.commit()
    return month.id, ids


@pytest.fixture
def env(db):
    with db.session_factory() as s:
        month, ids = _seed(s)
    with TestClient(create_app(db)) as client:
        yield client, db, ROOT + str(month), ids


def _form(client, url, **overrides):
    state = client.get(url).json()
    payload = dict(
        context=state["context"],
        kind="deposit",
        previous_id=state["accounts"][0]["id"],
        target_id=state["accounts"][0]["id"],
        source="agreement",
        reference="Первый · май",
        opened="2030-05-01",
        maturity="2030-06-15",
        rate="13.10",
        opening="1040.67",
        returned="1000",
        returned_on="2030-04-30",
        interest="5.76",
        principal_used="980",
        interest_used="4.67",
        other="21",
        fresh="35",
        withdrawn="11",
    )
    return payload | overrides


def _check(client, url, p):
    response = client.post(url + "/preview", json=p)
    assert response.status_code == 200, response.text
    plan = response.json()
    return plan["item"], dict(proposal=p, token=plan["token"], confirmed=True)


def _apply(client, url, p):
    _, body = _check(client, url, p)
    response = client.post(url + "/apply", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert client.post(url + "/apply", json=body).status_code == 409
    return next(r for r in client.get(url).json()["history"] if r["receipt"] == result["receipt"])


def _linked(client, url, **params):
    keys = {row["kind"]: row["key"] for row in client.get(url).json()["legs"]}
    return _form(
        client,
        url,
        **(
            dict(
                opening_key=keys["deposit_opening"],
                principal_key=keys["principal"],
                interest_key=keys["deposit_interest"],
                bridge_key=keys["bridge"],
                opening=None,
                returned=None,
                returned_on=None,
                interest=None,
            )
            | params
        ),
    )


def test_new_savings_number_requires_a_different_account(env):
    client, _, url, (_, _, c, _) = env
    same = _form(client, url, kind="savings", previous_id=c, target_id=c, maturity=None)
    assert client.post(url + "/preview", json=same).status_code == 422


def _savings_move(env):
    client, db, url, (_, _, old, new) = env
    with db.session_factory() as s:
        upload(
            s,
            csv_file(
                _credit("01.05.2030", "5.76", INTEREST, SOURCE_A, category="Накопления"),
                _credit("01.05.2030", "5.76", INTEREST, SOURCE_B, category="Накопления"),
                _credit(
                    "01.05.2030", "1040.67", "Перевод", SOURCE_B, category="Между своими счетами"
                ),
            ),
            month="2030-05",
        )
        s.commit()
    legs = client.get(url).json()["legs"]
    opening = next(r for r in legs if r["kind"] == "own_credit")
    interest = {r["account_key"]: r["key"] for r in legs if r["kind"] == "savings_interest"}
    return _form(
        client,
        url,
        kind="savings",
        source="statement",
        previous_id=old,
        target_id=new,
        maturity=None,
        opening_key=opening["key"],
        interest_key=interest[sha256(SOURCE_A.encode()).hexdigest()],
    ), interest[opening["account_key"]]


def test_unbound_savings_interest_cannot_come_from_opening_number(env):
    client, db, url, _ = env
    proposal, foreign = _savings_move(env)
    conflict = dict(proposal, interest_key=foreign)
    assert client.post(url + "/preview", json=conflict).status_code == 422
    saved = _apply(client, url, proposal)
    assert not saved["stale"]
    # Reproduce a receipt recorded before distinct bank numbers were checked.
    leg = next(row for row in client.get(url).json()["legs"] if row["key"] == foreign)
    leg.pop("reserved_by")
    with db.session_factory() as s:
        row = s.get(SavingRenewal, saved["id"])
        original = json.loads(row.evidence_json)
        original["legs"]["interest"] = leg
        row.evidence_json = json.dumps(original, sort_keys=True)
        s.commit()
    assert client.get(url).json()["history"][0]["stale"]


def test_unbound_savings_opening_rechecked_against_later_binding(env):
    client, db, url, (_, _, _, new) = env
    proposal, _ = _savings_move(env)
    saved = _apply(client, url, proposal)
    with db.session_factory() as s:
        s.add(AlfaSavingsLink(account_id=new, source_key=sha256(TRANSIT.encode()).hexdigest()))
        s.commit()
    assert client.get(url).json()["history"] == [dict(saved, stale=True)]


def test_unbound_savings_next_move_keeps_the_intermediate_number(env):
    client, db, url, (_, _, _, previous) = env
    proposal, _ = _savings_move(env)
    parent = _apply(client, url, proposal)
    with db.session_factory() as s:
        month = create_reporting_month(s, year=2030, month=6, snapshot_date=date(2030, 6, 30))
        url = ROOT + str(month.id)
        new = create_account(s, name="Следующая копилка", account_type="savings").id
        upload(
            s,
            csv_file(
                _credit("01.06.2030", "5.76", INTEREST, SOURCE_A, category="Накопления"),
                _credit("01.06.2030", "5.76", INTEREST, SOURCE_B, category="Накопления"),
                _credit("01.06.2030", "1040.67", "Перевод", NEW, category="Между своими счетами"),
            ),
            month="2030-06",
        )
        s.commit()
    state = client.get(url).json()
    rows = [r for r in state["legs"] if r["booked"] == "2030-06-01"]
    opening = next(r for r in rows if r["kind"] == "own_credit")
    interest = {r["account_key"]: r["key"] for r in rows if r["kind"] == "savings_interest"}
    payload = dict(
        proposal,
        previous_id=previous,
        target_id=new,
        reference="Второй · июнь",
        opened="2030-06-01",
        returned_on="2030-05-31",
        context=state["context"],
        opening_key=opening["key"],
        interest_key=interest[sha256(SOURCE_A.encode()).hexdigest()],
    )
    assert client.post(url + "/preview", json=payload).status_code == 422
    payload["interest_key"] = interest[parent["legs"]["opening"]["account_key"]]
    moved = _apply(client, url, payload)
    assert moved["parent_id"] == parent["id"] and not moved["stale"]


def test_savings_interest_requires_the_bound_previous_number(env):
    client, db, url, (_, _, old, _) = env
    with db.session_factory() as s:
        s.add(AlfaSavingsLink(account_id=old, source_key=sha256(SOURCE_A.encode()).hexdigest()))
        s.commit()
    proposal, foreign = _savings_move(env)
    # Same date, amount and last four digits. Only the old number is bound.
    conflict = dict(proposal, interest_key=foreign)
    assert client.post(url + "/preview", json=conflict).status_code == 422
    assert not client.get(url).json()["history"]
    saved = _apply(client, url, proposal)
    assert not saved["stale"] and saved["legs"]["interest"]["account_id"] == old


def test_unbound_savings_interest_rechecked_against_later_binding(env):
    client, db, url, (_, _, old, _) = env
    proposal, _ = _savings_move(env)
    saved = _apply(client, url, proposal)
    assert not saved["stale"] and saved["legs"]["interest"]["account_id"] is None
    with db.session_factory() as s:
        # A different number is later bound. The selected statement row itself is unchanged.
        s.add(AlfaSavingsLink(account_id=old, source_key=sha256(TRANSIT.encode()).hexdigest()))
        s.commit()
    state = client.get(url).json()
    assert state["history"] == [dict(saved, stale=True)]
    revised = dict(proposal, revises_id=saved["id"], context=state["context"], rate="12")
    assert client.post(url + "/preview", json=revised).status_code == 422


def test_unrelated_chains_cannot_claim_different_payments_of_one_old_contract(env):
    client, db, url, (_, b, _, _) = env
    with db.session_factory() as s:
        _bank(s, extra=(_credit("29.04.2030", "5.76", PAYOUT),))
    _apply(client, url, _linked(client, url))
    other = next(
        r
        for r in client.get(url).json()["legs"]
        if r["kind"] == "deposit_interest" and not r["reserved_by"]
    )
    conflict = _form(
        client,
        url,
        previous_id=b,
        target_id=b,
        opened="2030-05-27",
        returned_on="2030-05-27",
        reference="B",
        interest_key=other["key"],
    )
    assert client.post(url + "/preview", json=conflict).status_code == 422


def test_cannot_assign_other_chain_interest(env):
    cl, db, url, (a, b, _, _) = env
    with db.session_factory() as s:
        _bank(s)
    first = _apply(cl, url, _linked(cl, url))
    with db.session_factory() as s:
        month = create_reporting_month(s, year=2030, month=6, snapshot_date=date(2030, 6, 30))
        target = ROOT + str(month.id)
        prior = s.scalar(select(SavingContract.id).where(SavingContract.account_id == b))
        s.commit()
        save_contract(
            s,
            b,
            SavingChange(
                previous_id=prior,
                confirmed=True,
                terms=SavingTerms(
                    effective_on=date(2030, 5, 1),
                    start_date=date(2030, 5, 1),
                    term_kind="fixed",
                    end_date=date(2030, 6, 15),
                    rate_bps=1225,
                ),
            ),
        )
        upload(
            s,
            csv_file(
                *[
                    _credit(
                        "15.06.2030",
                        "5.76",
                        PAYOUT.replace("REF-B", ref).replace("01.03.2030", "01.05.2030"),
                    )
                    for ref in ("REF-A", "REF-C")
                ]
            ),
            month="2030-06",
        )
        s.commit()
    legs = cl.get(target).json()["legs"]
    assert (
        len(
            {
                leg["contract_hint"]
                for leg in legs
                if leg["kind"] == "deposit_interest" and leg["booked"] == "2030-06-15"
            }
        )
        == 2
    )
    payout = next(
        v
        for v in legs
        if v["contract"] == first["legs"]["opening"]["contract"] and v["kind"] == "deposit_interest"
    )
    p = _form(
        cl,
        target,
        previous_id=b,
        target_id=b,
        reference="B",
        opened="2030-06-15",
        returned_on="2030-06-15",
        maturity="2030-08-20",
        interest_key=payout["key"],
    )
    assert cl.post(target + "/preview", json=p).status_code == 422
    _apply(cl, target, dict(p, previous_id=a, target_id=a, reference="A2"))


def test_partial_funding_cannot_exceed_open_sources_after_withdrawals(env):
    client, _, url, _ = env
    proposal = _form(
        client, url, principal_used=None, interest_used="5.76", other="0", fresh="0", withdrawn="0"
    )
    assert client.post(url + "/preview", json=proposal).status_code == 422
    proposal.update(opening="1005.76", withdrawn="0.01")
    assert client.post(url + "/preview", json=proposal).status_code == 422
    proposal.update(withdrawn="0")
    item, _ = _check(client, url, proposal)
    assert item["amounts"]["principal_used"] is None


def test_two_chains_crossover_exact_kopecks_replay_readback_and_financial_isolation(env):
    client, db, url, (a, b, _, _) = env
    with db.session_factory() as s:
        _bank(s)
    state = client.get(url)
    assert "no-store" in state.headers["cache-control"]
    assert "SYNTH" not in state.text and "REF-A" not in state.text and TRANSIT not in state.text
    assert len(state.json()["legs"]) == 4
    assert state.json()["accounts"][0]["last_closed"] == dict(
        day="2030-04-30", kind="deposit", amount="1000.00", rate="12.25"
    )
    assert len(state.json()["suggestions"]) == 1
    first = _apply(client, url, _linked(client, url))
    assert first["previous_terms"]["maturity"] == "2030-04-30"
    assert first["returned_on"] == "2030-04-30"
    assert first["amounts"]["remaining"] == "10.09"
    assert first["amounts"]["unallocated"] == "0.00"
    assert first["amounts"]["interest"] == "5.76" and not first["missing"]
    assert not first["stale"]
    assert not client.get(url).json()["suggestions"]
    other = client.get(url).json()["accounts"][1]
    assert other["terms"]["maturity"] == "2030-05-27"
    duplicate = _linked(client, url, previous_id=b, target_id=b, reference="Другой")
    assert client.post(url + "/preview", json=duplicate).status_code == 422
    with db.session_factory() as s:
        _bank(s)
    assert client.get(url).json()["history"] == [first]
    second = _apply(
        client,
        url,
        _form(
            client,
            url,
            previous_id=b,
            target_id=b,
            opened="2030-05-27",
            returned_on="2030-05-27",
            maturity="2030-08-25",
            reference="Второй · май",
        ),
    )
    assert second["parent_id"] is None and first["parent_id"] is None
    assert second["target_id"] == b and first["target_id"] == a
    with db.session_factory() as s:
        june = create_reporting_month(s, year=2030, month=6, snapshot_date=date(2030, 6, 30))
        june_url = ROOT + str(june.id)
    third = _apply(
        client,
        june_url,
        _form(
            client,
            june_url,
            opened="2030-06-15",
            maturity="2030-08-01",
            returned_on="2030-06-15",
            reference="Первый · июнь",
        ),
    )
    assert third["parent_id"] == first["id"]
    assert third["previous_terms"]["id"] == first["terms_id"]
    assert third["prior_difference"] == "-40.67"
    assert client.get(june_url).json()["accounts"][1]["terms"]["id"] == second["terms_id"]
    with db.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(DepositSnapshot)) == 3
        assert s.scalar(select(func.sum(DepositSnapshot.actual_interest_received_kopecks))) == 1728
        assert s.scalar(select(func.count()).select_from(IncomeEntry)) == 0
        assert s.scalar(select(func.count()).select_from(SavingRenewal)) == 3


def test_partial_screenshot_can_be_completed_without_overwriting_previous_values(env):
    client, db, url, (a, b, c, d) = env
    p = _form(
        client,
        url,
        kind="savings",
        previous_id=c,
        target_id=d,
        source="screenshot",
        maturity=None,
        rate=None,
        interest=None,
        returned=None,
        returned_on=None,
        principal_used=None,
        interest_used=None,
        fresh=None,
        withdrawn=None,
    )
    saved = _apply(client, url, p)
    assert saved["source"] == "screenshot"
    assert "returned" in saved["missing"]
    assert saved["amounts"]["interest"] is None and saved["amounts"]["remaining"] is None
    assert saved["amounts"]["unallocated"] == "1019.67"
    state = client.get(url).json()
    assert state["accounts"][2]["terms"]["redeemed"]
    assert state["accounts"][3]["terms"]["kind"] == "open"
    assert client.post(url + "/preview", json={**p, "context": state["context"]}).status_code == 422
    revised = _apply(
        client,
        url,
        _form(
            client,
            url,
            kind="savings",
            previous_id=c,
            target_id=d,
            revises_id=saved["id"],
            maturity=None,
        ),
    )
    assert revised["previous_terms"] == saved["previous_terms"]
    assert client.get(url).json()["history"] == [revised]
    with db.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(SavingRenewal)) == 2
        assert (
            s.get(SavingContract, saved["terms_id"]).terms_json
            != s.get(SavingContract, revised["terms_id"]).terms_json
        )
    conflict = _form(client, url, previous_id=a, target_id=b, reference="Иная отметка")
    assert client.post(url + "/preview", json=conflict).status_code == 422


@pytest.mark.parametrize(
    "field,value",
    [
        ("opening", "1040.66"),
        ("opening", "1040.68"),
        ("opening", "1040.677"),
        ("returned", "979.99"),
        ("interest", "4.66"),
        ("withdrawn", "21.10"),
        ("fresh", -1),
        ("other", False),
        ("returned", None),
        ("interest", None),
        ("opened", "2030-04-30"),
        ("returned_on", "2030-05-02"),
        ("maturity", "2030-04-30"),
        ("kind", "savings"),
        ("opened", 1900000000),
        ("rate", "-1"),
    ],
)
def test_impossible_breakdown_and_contract_rejected(env, field, value):
    client, db, url, _ = env
    resp = client.post(url + "/preview", json=_form(client, url, **{field: value}))
    assert resp.status_code == 422, resp.text
    assert client.get(url).json()["history"] == []


def test_same_amount_on_another_transit_account_is_not_a_match(env):
    client, db, url, _ = env
    with db.session_factory() as s:
        _bank(s, card="8" * 20)
    assert not client.get(url).json()["suggestions"]
    assert client.post(url + "/preview", json=_linked(client, url)).status_code == 422


def test_equal_credits_preserve_choices_no_auto_link_or_duplicate_spending(env):
    client, db, url, (a, b, _, _) = env
    with db.session_factory() as s:
        _bank(s, extra=[_credit("30.04.2030", "1000", "Возврат тела вклада")])
    candidates = [r for r in client.get(url).json()["legs"] if r["kind"] == "principal"]
    assert [r["ordinal"] for r in candidates] == [1, 2]
    assert all(r["occurrences"] == 2 for r in candidates)
    assert client.get(url).json()["suggestions"][0]["principal"] == [r["key"] for r in candidates]
    first = _apply(client, url, _form(client, url, principal_key=candidates[1]["key"]))
    assert first["legs"]["principal"]["ordinal"] == 2
    duplicate = _form(
        client,
        url,
        previous_id=b,
        target_id=b,
        principal_key=candidates[1]["key"],
        reference="Второй",
    )
    assert client.post(url + "/preview", json=duplicate).status_code == 422
    other = _apply(client, url, dict(duplicate, principal_key=candidates[0]["key"]))
    assert other["legs"]["principal"]["ordinal"] == 1


def test_partial_does_not_turn_a_debit_into_a_documented_opening(env):
    client, db, url, _ = env
    with db.session_factory() as s:
        _bank(s)
    assert (
        client.post(url + "/preview", json=_linked(client, url, opening_key=None)).status_code
        == 422
    )
    item = _apply(client, url, _linked(client, url, opening_key=None, bridge_key=None))
    assert item["amounts"]["opening"] is None and item["amounts"]["unallocated"] is None
    assert "opening" in item["missing"]
    assert (
        client.post(
            url + "/preview",
            json=_linked(client, url, opening_key=None, bridge_key=None, revises_id=item["id"]),
        ).status_code
        == 422
    )


def test_old_payout_cannot_use_the_opening_contract_identifier(env):
    client, db, url, _ = env
    with db.session_factory() as s:
        _bank(s, extra=[_credit("30.04.2030", "5.76", PAYOUT.replace("REF-B", "REF-A"))])
    state = client.get(url).json()
    foreign = next(
        r
        for r in state["legs"]
        if r["kind"] == "deposit_interest" and r["key"] not in state["suggestions"][0]["interest"]
    )
    assert (
        client.post(
            url + "/preview", json=_linked(client, url, interest_key=foreign["key"])
        ).status_code
        == 422
    )


def test_snapshot_without_terms_also_protects_a_neighbouring_deposit(env):
    client, db, url, _ = env
    with db.session_factory() as s:
        neighbour = create_account(s, name="Без срока", account_type="deposit")
        earlier = create_reporting_month(s, year=2030, month=3, snapshot_date=date(2030, 3, 31))
        create_deposit_snapshot(
            s,
            reporting_month_id=earlier.id,
            account_id=neighbour.id,
            name=neighbour.name,
            deposit_type="deposit",
            balance="500",
            annual_rate="5",
        )
        number = neighbour.id
    assert (
        client.post(url + "/preview", json=_form(client, url, target_id=number)).status_code == 422
    )


def test_withdrawn_sources_stale_and_lost_confirmation(env):
    client, db, url, _ = env
    with db.session_factory() as s:
        _bank(s)
    _, body = _check(client, url, _linked(client, url))
    assert client.post(url + "/apply", json={**body, "confirmed": False}).status_code == 409
    assert client.post(url + "/apply", json={**body, "confirmed": 1}).status_code == 422
    invalid = ("0" if body["token"][0] != "0" else "1") + body["token"][1:]
    assert client.post(url + "/apply", json={**body, "token": invalid}).status_code == 409
    with db.session_factory() as s:
        debit = s.scalar(select(SpendingOperation).where(SpendingOperation.direction == "Списание"))
        debit.status = "В обработке"
        s.commit()
    assert client.post(url + "/apply", json=body).status_code == 409
    assert client.get(url).json()["history"] == []
    _apply(
        client,
        url,
        _form(
            client,
            url,
            opening_key=next(
                r["key"] for r in client.get(url).json()["legs"] if r["kind"] == "deposit_opening"
            ),
        ),
    )
    with db.session_factory() as s:
        row = s.scalar(select(SpendingOperation).where(SpendingOperation.account == NEW))
        row.status = "Отменён"
        s.commit()
    assert client.get(url).json()["history"][0]["stale"]


def test_closed_month_is_read_only_even_with_an_old_preview(env):
    client, db, url, _ = env
    _, body = _check(client, url, _form(client, url))
    with db.session_factory() as s:
        month = s.get(ReportingMonth, int(url.split("/")[-1]))
        month.status = "closed"
        s.commit()
    assert client.post(url + "/apply", json=body).status_code == 409
    assert not client.get(url).json()["editable"]
    assert client.get(url).json()["history"] == []


def test_renewal_migration_preserves_existing_data_and_rejects_loss(tmp_path):
    import sqlite3

    path = tmp_path / "saving.db"
    assert run_alembic(path, "upgrade", "0090_diary_labels").returncode == 0
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO accounts (id,name,account_type) VALUES(1, 'Sample', 'deposit')")
        c.execute("INSERT INTO saving_contracts VALUES(1,'1','2030-05-02',1,'{}')")
    assert run_alembic(path, "upgrade", "0091_saving_renewals").returncode == 0
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT count(*) FROM saving_contracts").fetchone() == (1,)
        assert c.execute("SELECT count(*) FROM saving_renewals").fetchone() == (0,)
    assert run_alembic(path, "downgrade", "0090_diary_labels").returncode == 0
    assert run_alembic(path, "upgrade", "0091_saving_renewals").returncode == 0
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO saving_renewals VALUES(1,1,NULL,1,NULL,NULL,'ref','{}')")
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    refused = run_alembic(path, "downgrade", "0090_diary_labels")
    assert refused.returncode != 0 and "cannot discard" in refused.stderr
