"""Only the monthly overview groups limitations. The original observations stay recoverable."""

from copy import deepcopy

from test_owner_reference_api import DAY, ISIN, PREFIX, _fixed, _save
from test_owner_reference_api import client as client

from hermes_finance.services.bond_facts import bond_report
from hermes_finance.services.overview_limits import compact_limits
from hermes_finance.services.saving_contracts import savings_report


def _overview(bonds=None, savings=None, performance=None, data=None):
    finance = {
        "bond_review": bonds or {"records": []},
        "savings": savings or {"records": []},
        "flow_review": {"performance": performance},
        "sections": {"capital_flow_twrr": {"data": data}},
        "reading_notes": {"guide": ""},
    }
    compact_limits(finance)
    return finance


def test_same_code_preserves_scope_dates_multiplicity_and_individual_zero_rates():
    row = dict(account_ref="a", instrument_ref="x", day="2030-01-31", price_day=None, reason="gap")
    positions = [
        row,
        row | dict(instrument_ref="y"),
        row,
        row | dict(account_ref="b"),
        row | dict(day="2029-12-31"),
        row | dict(price_day="2030-01-30"),
        row | dict(reason="other"),
    ]
    performance = dict(positions=positions, membership_complete=False, start="2029-12-31")
    missing = dict(
        availability="not_computable", value=None, reason_codes=["gap"], reason_messages=["A"]
    )
    zero = dict(availability="available", value="0", reason_codes=[], reason_messages=[])
    rates = [missing, zero, missing | dict(reason_messages=["B"]), deepcopy(missing), zero]
    accounts = [dict(account_ref=str(i), twrr=rate) for i, rate in enumerate(rates)]
    data = dict(accounts=accounts, calculation_window={"start_date": performance["start"]})
    _overview(performance=performance, data=data)
    groups = performance["positions"]
    assert len(groups) == 5 and groups[0]["instrument_refs"] == ["x", "y", "x"]
    assert not performance["membership_complete"]
    assert data["calculation_window"]["start_date"] == performance["start"]
    assert [a["account_refs"] for a in data["accounts"]] == [["0", "3"], ["1"], ["2"], ["4"]]
    assert {ref: a["twrr"] for a in data["accounts"] for ref in a["account_refs"]} == {
        a["account_ref"]: a["twrr"] for a in accounts
    }


def test_variable_coupon_and_offer_are_separate_scenarios_with_original_reasons(client):
    from hermes_finance.persistence import ReportingMonth

    facts = _fixed(
        coupon_type="variable", coupons_per_year=2, offer_status="call", offer_date="2030-07-31"
    )
    schedule = facts["schedule"]
    schedule["complete"] = False
    schedule["payments"].insert(
        0, dict(date="2030-07-31", coupon_kopecks=1300, principal_kopecks=0)
    )
    offer = _fixed()["schedule"]
    offer["payments"][0].update(date="2030-07-31", coupon_kopecks=1300)
    facts["offer_schedule"] = offer | dict(redemption_kopecks=97000)
    _save(client, **facts)
    refs = {1: "acct-a", 2: "acct-b", 3: "acct-c"}
    with client.app.state.database.session_factory() as session:
        month = session.get(ReportingMonth, 1)
        full = bond_report(session, month, today=DAY, accounts=refs, instruments={1: "inst-x"})
        unknown = savings_report(session, month, refs)
    report = _overview(deepcopy(full), unknown)
    bonds = report["bond_review"]
    original = full["records"][0]
    row = bonds["records"][0]
    assert row["isin"] == ISIN and bonds["counts"] == full["counts"]
    values = row["known_at_snapshot"]["values"]
    assert values["coupons_per_year"] == 2
    plan = values[f"schedule.{DAY}"]
    assert "payments" not in plan and plan["payment_count"] == 2
    assert plan["coupon_amounts_vary"] and not plan["complete"]
    assert plan["next_payment"]["total_kopecks"] == 1300 and plan["last_date"] == "2031-01-31"
    assert values[f"offer_schedule.{DAY}"]["next_payment"]["total_kopecks"] == 98300
    for old, new in zip(original["positions"], row["positions"], strict=True):
        assert old["account_ref"] == new["account_ref"]
        for source, summary in zip(old["yields"], new["yields"], strict=True):
            assert summary["percent"] is None
            assert bonds["reason_sets"][summary["reason_codes"]] == source["reason_codes"]
    assert unknown["records"][0]["end_date"] is None
    assert unknown["records"][0]["rate_bps"] is None


def test_open_term_differs_from_unknown_and_zero_rate_is_known(client):
    from hermes_finance.persistence import ReportingMonth

    terms = dict(effective_on=str(DAY), purpose="goal", term_kind="open", rate_bps=0)
    response = client.put(PREFIX + "/savings/accounts/3", json=dict(confirmed=True, terms=terms))
    assert response.is_success
    with client.app.state.database.session_factory() as session:
        savings = savings_report(session, session.get(ReportingMonth, 1), {3: "acct-c"})
    report = _overview(savings=savings)
    assert "annual_rate_pct" in report["reading_notes"]["guide"]
    item = savings["records"][0]
    assert item["rate_bps"] == 0 and item["start_date"] is None
    assert (
        not {"end_date", "returned_kopecks", "obligation_kopecks", "rollover_matches"} & item.keys()
    )


def test_later_offer_without_price_and_unconfirmed_maturity_do_not_imply_payout():
    past = _fixed()["schedule"]
    key = f"schedule.{DAY}"
    current = {key: past, "maturity_date": "2031-02-28"}
    later = {"offer_" + key: deepcopy(past), "offer_date": "2031-01-31", "offer_status": "call"}
    row = dict(
        known_at_snapshot={"values": current},
        subsequent_observations={"values": later},
        missing=[],
        positions=[],
    )
    _overview(bonds={"records": [row]})
    assert not current[key]["end_date_confirmed"]
    assert later["offer_" + key]["end_date_confirmed"]
    for plan in (current[key], later["offer_" + key]):
        assert plan["next_payment"]["total_kopecks"] is None
        assert plan["next_payment"]["coupon_kopecks"] == 10000


def test_wire_format_keeps_source_indexes_and_computes_payment_before_serialization(client):
    from test_ai_spending_review_api import _read_zip
    from test_spending_diary import bank_row, csv_file, named_upload

    _save(client, **_fixed())
    with client.app.state.database.session_factory() as session:
        named_upload(session, csv_file(bank_row(amount="42")))
        session.commit()
    for mode in ("overview", "full"):
        report, _ = _read_zip(client.get("/api/export/ai-reviews/zip", params={"mode": mode}))
        facts = report["bond_review"]["records"][0]["known_at_snapshot"]
        assert type(facts["origins"]["nominal_kopecks"]) is int
        plan = facts["values"]["schedule.2030-01-31"]
        if mode == "overview":
            assert plan["next_payment"]["total_kopecks"] == "110000"
        else:
            assert plan["payments"][0]["principal_kopecks"] == "100000"
