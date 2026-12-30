"""Closed statement snapshots and the separate optional XML + PDF confirmation."""

from datetime import date

import pytest
from _statement_pdf import build_text_pdf
from test_owner_reference_api import (
    DAY,
    ISIN,
    PREVIOUS,
    _assert_skipped,
    _price_quote,
    _record,
    _save,
)
from test_owner_reference_api import database as database
from test_owner_reference_api import statement_pair as statement_pair
from test_statement_import_alfa_bond_prices import ACCOUNT, BOTTOM, OTHER, TOP
from test_statement_import_mybroker_preflight import run

from hermes_finance.services import source_intake
from hermes_finance.services import source_investment_proofs as proofs

SUNDAY = date(2029, 9, 30)
FRIDAY = date(2029, 9, 28)
NEXT = date(2029, 10, 31)


def pdf(day, *, price="85", value=1700, quantity=2):
    end = f"{day:%d.%m.%Y}"
    pages = []
    rows = (
        ((ACCOUNT, 1, 1000, "100"), (OTHER, 2, 2050, "100"))
        if day in (PREVIOUS, SUNDAY)
        else ((ACCOUNT, quantity, value, price), (OTHER, 3, 2580, "86"))
    )
    for account, count, total, current in rows:
        lines = [
            f"Счёт {account} на {end} В долларах",
            f"{total + 400} ₽",
            "",
            "0 ₽",
            "Оценка портфеля",
            f"на {end}",
            TOP,
            BOTTOM,
            "Облигации",
            f"Выпуск {ISIN} {account}-000 КЦБ ММВБ RUB "
            f"{count}  99  {current}  {total}  {total}  0 (0%)  0 (0%)  90%",
            "Всего Облигации",
        ]
        if not pages:
            lines[:0] = ["Инвестиционный отчёт", f"Период с 01.{day:%m.%Y} по {end}"]
        pages.append([(30, 810 - 18 * i, text) for i, text in enumerate(lines) if text])
    return build_text_pdf(pages)


def preview(client, day, *, count=2, **changes):
    originals = client.app.state.originals[day][:count]
    for index, (name, xml) in enumerate(originals):
        with client.app.state.database.session_factory() as session:
            source_intake.save_intake(
                session, document=xml, filename=name, request_id=f"saved-{day}-{index}"
            )
    result = run(client.app.state.database, originals, income_report=pdf(day, **changes))
    return result["source_return_preview"]


def confirm(client, check, request_id, *, replace=False):
    persistence = check["persistence"]
    assert persistence["available"], persistence
    with client.app.state.database.session_factory() as session:
        result = proofs.confirm(
            session,
            request_id=request_id,
            preview_digest=persistence["preview_digest"],
            form_token=persistence["form_token"],
            replace_existing=replace,
        )
    assert result["current"]


def signals(client):
    return [row["price_signal"] for row in _record(client, drop_threshold_percent=15)["positions"]]


def test_bond_card_reuses_identical_snapshot_and_rechecks_revised_pdf(statement_pair, monkeypatch):
    from collections import Counter

    client = statement_pair
    confirm(client, preview(client, PREVIOUS), "previous")
    confirm(client, preview(client, DAY), "current")
    read = source_intake.read_intake
    seen = Counter()

    def counted(session, original_id):
        seen[original_id] += 1
        return read(session, original_id)

    monkeypatch.setattr(source_intake, "read_intake", counted)
    original = _record(client, isin=ISIN)
    assert len(seen) == 4
    assert set(seen.values()) == {1}
    assert _record(client, isin=ISIN) == original
    assert set(seen.values()) == {1}
    assert original["positions"][0]["price_signal"]["clean_price_change_percent"] == "-15.0000"

    # Replacing just the PDF changes the evidence, even with unchanged XML.
    ids = set(seen)
    confirm(client, preview(client, DAY, price="84"), "revised", replace=True)
    seen.clear()
    revised = _record(client, isin=ISIN)
    assert seen == Counter({key: 1 for key in ids})
    assert revised["positions"][0]["price_signal"]["clean_price_change_percent"] == "-16.0000"
    assert _record(client, isin=ISIN) == revised
    assert seen == Counter({key: 1 for key in ids})


def test_pdf_pair_binds_two_accounts_and_preserves_financial_values(statement_pair):
    from test_ai_analysis_bundle_export import _forbid_sql_writes
    from test_ai_spending_review_api import _read_zip
    from test_spending_diary import md_file, upload

    from hermes_finance.services.flow_review import review

    client = statement_pair
    db = client.app.state.database
    with db.session_factory() as session:
        upload(session, md_file(("01.10", "100", "Книги", "Synthetic", "нал")), source="manual_md")
        session.commit()
        original = review(session, PREVIOUS, DAY)
    before = _record(client)["positions"]
    check = preview(client, PREVIOUS)
    assert check["pdf_bond_price_rows"] == 2
    _assert_skipped(signals(client)[0], "dated_quote_missing")
    confirm(client, check, "first")
    _assert_skipped(signals(client)[0], "alfa_pdf_price_missing")
    confirm(client, preview(client, DAY), "last")
    with _forbid_sql_writes(db.engine):
        after = _record(client, drop_threshold_percent=15)["positions"]
        for prior, row in zip(before, after, strict=True):
            assert prior["basis"] == row["basis"]
            assert prior["yields"] == row["yields"]
        one, two = results = signals(client)
        assert one["comparison_basis"] == two["comparison_basis"] == "alfa_pdf_prices"
        assert one["clean_price_change_percent"] == "-15.0000"
        assert one["early_rating_check"] is True
        assert two["clean_price_change_percent"] == "-14.0000"
        assert two["early_rating_check"] is False
        with db.session_factory() as session:
            assert review(session, PREVIOUS, DAY) == original
        for options in ({"overview": True}, {"include_purchases": True}):
            report, _ = _read_zip(
                client.get(
                    "/api/export/ai-reviews/zip", params=options | {"drop_threshold_percent": 15}
                )
            )
            [record] = report["bond_review"]["records"]
            assert [p["price_signal"] for p in record["positions"]] == results
    _save(client, quote=_price_quote(DAY, "85"))
    assert all(p["comparison_basis"] == "independent_quotes" for p in signals(client))


@pytest.mark.parametrize("statement_pair", [(SUNDAY, NEXT, FRIDAY)], indirect=True)
@pytest.mark.parametrize("accrued", [1000, None])
def test_weekend_uses_its_own_pdf_date_only(statement_pair, accrued):
    client = statement_pair
    _save(client, quote=_price_quote(NEXT, "84", accrued_unit_kopecks=accrued))
    for day in (SUNDAY, NEXT):
        confirm(client, preview(client, day), day.isoformat())
    first, second = signals(client)
    assert first["previous_price_date"] == second["previous_price_date"] == str(SUNDAY)
    assert first["comparison_basis"] == second["comparison_basis"] == "alfa_pdf_prices"
    assert first["clean_price_change_percent"] == "-15.0000"
    assert second["clean_price_change_percent"] == "-14.0000"


@pytest.mark.parametrize("statement_pair", [(SUNDAY, NEXT, FRIDAY)], indirect=True)
@pytest.mark.parametrize(("price", "pending"), [("84.9996", False), ("80", True)])
def test_explicit_quote_basis_checks_the_full_clean_amount(
    statement_pair, monkeypatch, price, pending
):
    from hermes_finance.services import flow_values

    client = statement_pair
    confirm(client, preview(client, SUNDAY), "first")
    confirm(client, preview(client, NEXT, price=price), "last")
    _save(client, quote=_price_quote(NEXT, "85", statement_basis="excluded"))
    if pending:
        monkeypatch.setattr(flow_values, "statement_confirmed", lambda *args: False)
    _assert_skipped(signals(client)[0], "alfa_pdf_price_conflict")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"price": "—"}, "alfa_pdf_price_missing"),
        ({"price": "95"}, "alfa_pdf_price_conflict"),
        ({"quantity": 1}, "alfa_pdf_price_conflict"),
        ({"value": 1701}, "alfa_pdf_price_conflict"),
    ],
)
def test_pdf_gaps_are_local_to_holding(statement_pair, changes, reason):
    client = statement_pair
    confirm(client, preview(client, PREVIOUS), "first")
    confirm(client, preview(client, DAY, **changes), "last")
    one, two = signals(client)
    _assert_skipped(one, reason)
    assert two["clean_price_change_percent"] == "-14.0000"


def test_same_xml_mixed_batch_and_recheck_for_a_different_pdf(statement_pair):
    client = statement_pair
    confirm(client, preview(client, PREVIOUS), "first")
    confirm(client, preview(client, DAY, count=1), "one")
    one, two = signals(client)
    assert one["comparison_basis"] == "alfa_pdf_prices"
    _assert_skipped(two, "alfa_pdf_price_missing")
    mixed = preview(client, DAY)
    [prior] = mixed["persistence"]["replacements"]
    assert prior["same_source_evidence"] is True
    with pytest.raises(proofs.ProofError, match="replacement_not_confirmed"):
        confirm(client, mixed, "missing-consent")
    confirm(client, preview(client, DAY), "both", replace=True)
    assert all(row["comparison_basis"] == "alfa_pdf_prices" for row in signals(client))
    repeat = preview(client, DAY)["persistence"]
    assert not repeat["available"] and not repeat["replacements"]
    changed = preview(client, DAY, price="80")["persistence"]
    assert not any(p["same_source_evidence"] for p in changed["replacements"])


def test_newest_stale_proof_does_not_supply_a_price(statement_pair):
    client = statement_pair
    confirm(client, preview(client, PREVIOUS), "first")
    confirm(client, preview(client, DAY), "last")
    confirm(client, preview(client, DAY, price="84"), "revised", replace=True)
    assert signals(client)[0]["clean_price_change_percent"] == "-16.0000"
    with client.app.state.database.session_factory() as session:
        name, xml = client.app.state.originals[DAY][0]
        source_intake.save_intake(
            session, filename=name, document=xml + b"\n", request_id="new-overlap"
        )
    one, two = signals(client)
    _assert_skipped(one, "alfa_pdf_price_unverified")
    assert two["clean_price_change_percent"] == "-14.0000"


def test_v38_evidence_stays_current_without_inventing_prices(database, monkeypatch):
    from test_statement_import_mybroker_preflight import save_semantics_proof

    previous = save_semantics_proof(database, monkeypatch, proofs._PDF_BOUNDARY_REVISION, "v38")
    with database.session_factory() as session:
        assert proofs.read_reports(session) == previous
        assert previous[0]["status"] == "current"


def test_price_recheck_keeps_the_whole_v38_batch_and_the_monthly_returns(database, monkeypatch):
    from dataclasses import replace

    from test_portfolio_dietz_service import END, NAMES, save_joint_month
    from test_statement_import_mybroker import FILENAME
    from test_statement_import_mybroker_preflight import investment_original

    from hermes_finance.services import portfolio_dietz, source_report_preview

    with monkeypatch.context() as patch:
        patch.setattr(proofs, "SEMANTICS_REVISION", proofs._PDF_BOUNDARY_REVISION)
        old = save_joint_month(database, patch)
    with database.session_factory() as session:
        before = portfolio_dietz.build_portfolio_dietz(session, month_end=END)
    assert before["modified_dietz_return"] and before["xirr_period_return"]
    updated = replace(old, bond_prices=tuple((a, i, "100") for a, i in old.positions))
    monkeypatch.setattr(source_report_preview, "extract_pdf_text_layer", lambda _: None)
    monkeypatch.setattr(source_report_preview, "parse_investment_report", lambda *_: updated)
    originals = [
        (
            FILENAME.replace(NAMES[0], a),
            investment_original().replace(NAMES[0].encode(), a.encode()),
        )
        for a in NAMES
    ]

    def check(files):
        result = run(database, files, income_report=b"pdf", bond_price_recheck=True)
        return result["source_return_preview"]["persistence"]

    partial = check(originals[:1])
    assert not partial["available"] and "form_token" not in partial
    assert partial["reason_codes"] == ["investment_proof_joint_xml_required"]
    full = check(originals)
    assert full["available"] and len(full["replacements"]) == 2
    with database.session_factory() as session:
        proofs.confirm(
            session,
            form_token=full["form_token"],
            preview_digest=full["preview_digest"],
            request_id="price-recheck",
            replace_existing=True,
        )
        assert portfolio_dietz.build_portfolio_dietz(session, month_end=END) == before
