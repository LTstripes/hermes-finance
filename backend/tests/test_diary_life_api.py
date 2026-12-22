"""Owner annotations on synthetic counted facts only, including combined AI exports."""

import json
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_diary_mortgage_service import _house
from test_spending_diary import MONTH, bank_row, csv_file, md_file, named_upload, upload
from test_spending_diary import db as db

from hermes_finance.main import create_app
from hermes_finance.persistence import SpendingOperation, SpendingPaymentRule
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
from hermes_finance.services.diary_analysis_life import _refund_problem
from hermes_finance.services.diary_analysis_review import enrich_spending_review

BASE = "/api/spending/analysis/"
URL = BASE + MONTH


def get(client, url=URL):
    result = client.get(url)
    assert result.status_code == 200, result.text
    return result.json()


def save(client, kind="mark", url=URL, **fields):
    data = get(client, url)
    body = dict(kind=kind, revision=data["editor"]["revision"], **fields)
    result = client.put(url, json=body)
    assert result.status_code == 200, result.text
    after = get(client, url)
    assert after["editor"]["revision"] == result.json()["revision"]
    assert data["diary"] == after["diary"]
    return after


def review(session, paired):
    report = assemble_ai_spending_review(
        session, generated_at="2030-11-30T12:30:00+03:00" if paired else None
    )
    if report["schema_version"] == "1.2.0":
        enrich_spending_review(session, report)
    return report


def test_groups_effect_preview_undo_per_purchase_and_large_repeats(db):
    row = bank_row(amount="25000", category="Телефон", merchant="PRIVATE VENDOR")
    small = bank_row(amount="24999.99", category="PRIVATE LABEL", merchant="PRIVATE VENDOR")
    with db.session_factory() as s:
        named_upload(s, csv_file(row, row, small))
        s.commit()
    with TestClient(create_app(db)) as client:
        first = get(client)
        assert first["life"]["known"] == first["life"]["unknown"] == "74999.99"
        assert len(first["life"]["large"]) == 2
        assert first["editor"]["rows"][0]["suggestions"] == ["Связь", "Техника"]
        change = dict(
            kind="alias", revision=first["editor"]["revision"], ref="e1", group_name="Связь"
        )
        with _forbid_sql_writes(db.engine):
            response = client.post(URL + "/preview", json=change)
            assert response.status_code == 200, response.text
            assert response.json() == dict(
                count=2,
                months=1,
                refs=["e1", "e2"],
                amount="50000.00",
                target="Связь",
                before="0.00",
                after="50000.00",
            )
            assert get(client)["life"] == first["life"]
        assert client.put(URL, json=change).status_code == 200
        assert client.put(URL, json=change).status_code == 409
        after = save(client, ref="e2", cadence="one_off", group_name="Техника")
        assert [r["group"] for r in after["editor"]["rows"]] == ["Связь", "Техника", "Без группы"]
        after = save(client, kind="alias", ref="e1", group_name=None)
        assert [r["group"] for r in after["editor"]["rows"]] == [
            "Без группы",
            "Техника",
            "Без группы",
        ]
        after = save(client, kind="threshold", amount="24999.99")
        assert len(after["life"]["large"]) == 3
        with db.session_factory() as s:
            named_upload(s, csv_file(row, row, small))
            s.commit()
            assert get(client)["life"] == after["life"]
            with _forbid_sql_writes(db.engine):
                for paired in (True, False):
                    export = review(s, paired)
                    assert "PRIVATE" not in json.dumps(export)
                    month = export["months"][0]
                    summary = month["analysis"]["life"]
                    assert sum(Decimal(g["amount"]) for g in summary["groups"]) == Decimal(
                        month["known_subtotal"]
                    )
                    assert summary["threshold"] == "24999.99"
                    if paired:
                        assert "lines" not in summary and summary["detail"] == "ledger"
                        for entry in month["ledger"]["contributions"]:
                            assert {"ref", "bucket", "cadence", "group", "reason"} <= entry.keys()
                    else:
                        assert "lines" not in summary and month["ledger"] is None
            named_upload(s, csv_file(row, small), confirm_disappearance=True)
            s.commit()
        assert get(client)["life"]["one_off"] == "0.00"


def test_account_numbers_are_local_only_in_categories_aliases_events_and_large_purchases(db):
    numbers = [str(i) * 20 for i in range(1, 8)]
    account, merchant, first, second, alias, custom, event = numbers
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(
                *(
                    bank_row(
                        amount=str(amount),
                        category=category,
                        accountNumber=account,
                        merchant=f"Магазин {merchant}",
                    )
                    for amount, category in (
                        (26000, f"Досуг {first}"),
                        (27000, f"Досуг {second}"),
                        (28000, "Продукты"),
                    )
                )
            ),
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        save(client, kind="alias", ref="e1", group_name=f"Дом {alias}")
        save(client, ref="e1", event=f"Поездка {event}")
        local = save(client, ref="e2", group_name=f"Дом {custom}", event=f"Поездка {event}")
        assert [r["category"] for r in local["editor"]["rows"]] == [
            f"Досуг {first}",
            f"Досуг {second}",
            "Продукты",
        ]
        assert [r["group"] for r in local["life"]["large"]] == [
            "Продукты",
            f"Дом {custom}",
            f"Дом {alias}",
        ]
        assert local["life"]["event_totals"][0]["name"] == f"Поездка {event}"
    with _forbid_sql_writes(db.engine), db.session_factory() as s:
        for paired in (False, True):
            report = review(s, paired)
            encoded = json.dumps(report, ensure_ascii=False)
            assert all(number not in encoded for number in numbers)
            month = report["months"][0]
            labels = {item["amount"]: item["name"] for item in month["by_category"]}
            assert labels == {
                "26000.00": "Категория 1",
                "27000.00": "Категория 2",
                "28000.00": "Продукты",
            }
            life = month["analysis"]["life"]
            groups = {r["ref"]: r["group"] for r in life["large"]}
            assert groups == {"e1": "Группа 1", "e2": "Группа 2", "e3": "Продукты"}
            assert {r["name"] for r in life["groups"]} == set(groups.values())
            assert life["event_totals"] == [
                dict(name="Событие 1", amount="53000.00", count=2, refunds="0.00")
            ]
            if paired:
                for row in month["ledger"]["contributions"]:
                    assert row["category"] == labels[row["amount"]]
                assert {r["ref"]: r["group"] for r in month["ledger"]["contributions"]} == groups
                assert [r["event"] for r in month["ledger"]["contributions"]] == [
                    "Событие 1",
                    "Событие 1",
                    None,
                ]


def test_events_are_distinct_from_cadence_and_refunds_cross_months(db):
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(bank_row(amount="29000"), bank_row(amount="210", accountNumber="SYNTHETIC-B")),
        )
        upload(
            s,
            md_file(
                ("", "-7000", "Продукты", "PRIVATE INFO", "нал"),
                ("", "-23000", "Продукты", "PRIVATE INFO", "нал"),
                month="2030-11",
            ),
            source="manual_md",
            month="2030-11",
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        save(
            client,
            ref="e1",
            cadence="subscription",
            event="PRIVATE EVENT",
            group_name="PRIVATE CUSTOM",
        )
        first = save(client, ref="e2", cadence="one_off", event="PRIVATE EVENT")
        assert first["life"]["ordinary"] == first["life"]["one_off"] == "0.00"
        assert first["life"]["subscriptions"] == "29000.00"
        assert first["life"]["events"] == "29210.00"
        next_url = BASE + "2030-11"
        next_month = save(client, url=next_url, ref="e1", refund_of=MONTH + ":e1")
        assert next_month["life"]["events"] == "-7000.00"
        assert next_month["editor"]["rows"][0]["group"] == "PRIVATE CUSTOM"
        large = get(client)["life"]["large"][0]
        assert large["net"] == "22000.00" and large["refunds"] == [
            dict(month="2030-11", ref="e1", amount="-7000.00")
        ]
        assert (
            client.put(
                next_url,
                json=dict(
                    kind="mark",
                    revision=next_month["editor"]["revision"],
                    ref="e2",
                    refund_of=MONTH + ":e1",
                ),
            ).status_code
            == 422
        )
        with db.session_factory() as s:
            export = review(s, True)
            assert "PRIVATE" not in json.dumps(export)
            first, second = export["months"]
            assert (
                first["analysis"]["life"]["event_totals"][0]["name"]
                == second["analysis"]["life"]["event_totals"][0]["name"]
            )
            assert second["ledger"]["contributions"][0]["refund_of"] == MONTH + ":e1"
        save(client, url=next_url, ref="e1", refund_of=None)
        assert get(client)["life"]["large"][0]["net"] == "29000.00"


def test_reinstated_refund_disputes_the_entire_group_until_one_link_is_removed(db):
    next_url = BASE + "2030-11"
    pair = MONTH + ":e1"
    with db.session_factory() as s:
        named_upload(s, csv_file(bank_row(amount="100")))
        upload(
            s,
            md_file(
                ("03.11", "-80", "Продукты", "one", "нал"),
                ("04.11", "-70", "Продукты", "two", "нал"),
                month="2030-11",
            ),
            source="manual_md",
            month="2030-11",
        )
        first = s.scalar(
            select(SpendingOperation.id).where(SpendingOperation.amount_kopecks == -8000)
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        save(client, kind="threshold", amount="1")
        save(client, ref="e1", cadence="subscription", event="Поездка", group_name="Техника")
        save(client, url=next_url, ref="e1", refund_of=pair)
        assert get(client)["life"]["large"][0]["net"] == "20.00"
        with db.session_factory() as s:
            diary.decide_operation(s, first, action="not_spending")
            s.commit()
        save(client, url=next_url, ref="e1", refund_of=pair)
        assert get(client)["life"]["large"][0]["net"] == "30.00"
        with db.session_factory() as s:
            diary.decide_operation(s, first, action="refund", category="Продукты")
            s.commit()
        with _forbid_sql_writes(db.engine), db.session_factory() as s:
            data = get(client, next_url)
            assert data["life"]["known"] == data["life"]["unknown"] == "-150.00"
            assert [r["amount"] for r in data["editor"]["rows"]] == ["-80.00", "-70.00"]
            for row in data["editor"]["rows"]:
                assert row["reason"] == "refund_excess"
                assert row["edit"]["refund_of"] is None and row["event"] is None
                assert row["group"] == "Продукты"
            purchase, refunds = review(s, True)["months"]
            large = purchase["analysis"]["life"]["large"][0]
            assert large["refunds"] == [] and large["net"] == "100.00"
            for line in refunds["ledger"]["contributions"]:
                assert line["refund_of"] is None and line["reason"] == "refund_excess"
        change = dict(kind="mark", ref="e1", revision=data["editor"]["revision"], refund_of=pair)
        assert client.put(next_url, json=change).status_code == 422
        resolved = save(client, url=next_url, ref="e1", refund_of=None)
        assert resolved["editor"]["rows"][1]["edit"]["refund_of"] == pair
        assert get(client)["life"]["large"][0]["net"] == "30.00"


def test_refund_group_checks_both_sides_and_accepts_exact_total():
    purchase = dict(month=MONTH, date="2030-10-05", value=10000, pending=False)
    refund = {**purchase, "value": -5000}
    assert _refund_problem(purchase, [refund, refund]) is None
    assert _refund_problem(None, [refund]) == "lost_link"
    for change in (dict(pending=True), dict(value=0)):
        assert _refund_problem({**purchase, **change}, [refund]) == "refund_unverified"
        assert _refund_problem(purchase, [refund, {**refund, **change}]) == "refund_unverified"
    for change in (dict(date="2030-10-04"), dict(month="2030-09", date=None)):
        assert _refund_problem(purchase, [refund, {**refund, **change}]) == "refund_date"


def test_mortgage_scenario_and_partial_early_principal_never_replace_balance(db):
    with db.session_factory() as s:
        _house(s)
        named_upload(
            s, csv_file(bank_row(amount="850.10"), bank_row(amount="93"), bank_row(amount="30.45"))
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        early = save(client, ref="e1", mortgage="early")
        assert (
            early["mortgage"]["estimate"] == early["mortgage"]["ordinary_with_estimate"] == "123.45"
        )
        assert early["life"]["one_off"] == "850.10"
        save(client, ref="e2", mortgage="principal")
        paid = save(client, ref="e3", mortgage="interest")
        m = paid["mortgage"]
        assert m["estimate"] is None
        assert (
            m["payment"] == paid["life"]["ordinary"] == "123.45"
            and m["early_principal"] == "850.10"
        )
        assert m["balance"] == "10000.00" and m["balance_change"] is None


def test_schedule_and_repeat_suggestion_do_not_spend_twice(db):
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(bank_row(operationDate="03.09.2030")),
            month="2030-09",
            filename="Statement 01.09.2030 - 30.09.2030.csv",
        )
        named_upload(s, csv_file(bank_row()))
        op = s.scalar(select(SpendingOperation).where(SpendingOperation.month == "2030-09"))
        s.add(
            SpendingPaymentRule(
                operation_id=op.id,
                source="alfa",
                title="Schedule",
                month="2030-09",
                repeat=True,
                period_months=1,
            )
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        initial = get(client)
        assert initial["comparison"]["comparable"] and not initial["life"]["ordinary_comparable"]
        assert initial["editor"]["rows"][0]["recurring_hint"]
        assert initial["life"]["unknown"] == "500.00"
        after = save(client, ref="e1", cadence="subscription")
        assert after["life"]["ordinary"] == after["life"]["previous_ordinary"] == "500.00"
        assert after["life"]["ordinary_comparable"]
