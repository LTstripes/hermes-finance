"""Network-free, synthetic T-Invest statement price history checks."""

import json
import logging
from datetime import date, timedelta
from decimal import localcontext

import httpx2
import pytest

from hermes_finance.market_data import statement_prices
from hermes_finance.market_data.statement_prices import fill_missing
from hermes_finance.market_data.t_invest import TInvestClient
from hermes_finance.services.statement_closes import ClosePrices

DAY = date(2025, 3, 17)
NEXT = DAY + timedelta(days=1)
ISIN = "XX0000000001"
UID = "00000000-0000-4000-8000-000000000011"
OTHER = "00000000-0000-4000-8000-000000000022"
TOKEN = "synthetic-secret-marker"


def q(units, nano=0):
    return dict(units=str(units), nano=nano)


def candle(day):
    return dict(
        time=f"{day}T00:00:00Z",
        close=q(95, 547800000),
        isComplete=True,
        candleSourceType="CANDLE_SOURCE_EXCHANGE",
    )


def accrued(day):
    return dict(date=f"{day}T00:00:00Z", nominal=q(700), value=q(2, 408000000))


class Stub:
    def __init__(self, kind="share"):
        self.requests = []
        self.responses = {
            "FindInstrument": {"instruments": [dict(uid=UID, isin=ISIN)]},
            "GetInstrumentBy": {
                "instrument": dict(
                    uid=UID,
                    isin=ISIN,
                    instrumentType=kind,
                    currency="rub",
                    realExchange="REAL_EXCHANGE_MOEX",
                )
            },
            "BondBy": {
                "instrument": dict(
                    uid=UID, isin=ISIN, currency="rub", nominal=dict(currency="rub", **q(500))
                )
            },
            "GetCandles": {"candles": [candle(DAY), candle(NEXT)]},
            "GetAccruedInterests": {"accruedInterests": [accrued(DAY), accrued(NEXT)]},
        }
        self.status = 200
        self.before_response = None

    def __call__(self, r):
        method = r.url.path.rsplit("/", 1)[-1]
        self.requests.append((method, json.loads(r.content)))
        if self.before_response:
            self.before_response()
        return httpx2.Response(self.status, json=self.responses[method])

    def fill(self, path, days=(DAY,), token=TOKEN):
        with httpx2.Client(
            transport=httpx2.MockTransport(self), base_url="https://example.invalid/rest"
        ) as http:
            with TInvestClient(token=token, client=http, clock=lambda: NEXT) as client:
                return fill_missing(client, path, {(d, ISIN) for d in days})


@pytest.mark.parametrize(("kind", "expected"), [("share", "stock"), ("etf", "fund")])
def test_fill_exact_exchange_close_only_and_repeat_without_http(tmp_path, kind, expected, caplog):
    path = tmp_path / "quotes.json"
    stub = Stub(kind)
    with caplog.at_level(logging.INFO):
        first = stub.fill(path)
    assert (first.added, first.existing, first.missing, first.reasons) == (1, 0, 0, {})
    original = path.read_bytes()
    index = ClosePrices.read(path).index()
    assert set(index) == {(DAY, ISIN)}
    quote = index[DAY, ISIN]
    assert (quote.kind, quote.clean_rub, quote.accrued_rub) == (expected, "95.5478", None)
    assert [method for method, _ in stub.requests] == [
        "FindInstrument",
        "GetInstrumentBy",
        "GetCandles",
    ]
    assert stub.requests[0][1] == {"query": ISIN}
    _, query = stub.requests[-1]
    assert query["instrumentId"] == UID
    assert query["interval"] == "CANDLE_INTERVAL_DAY"
    assert query["candleSourceType"] == "CANDLE_SOURCE_EXCHANGE"
    stub.requests.clear()
    second = stub.fill(path)
    assert not stub.requests and second.existing == 1 and second.added == 0
    assert (
        path.read_bytes() == original
        and TOKEN.encode() not in original
        and UID.encode() not in original
    )
    assert not any(t in caplog.text for t in (ISIN, UID, TOKEN))


def test_bond_day_nominal_and_positive_or_zero_interest_do_not_round_previously(tmp_path):
    path = tmp_path / "quotes.json"
    stub = Stub("bond")
    stub.responses["GetAccruedInterests"]["accruedInterests"][1].update(value=q(0), nominal=q(500))
    with localcontext() as ctx:
        ctx.prec = 3
        result = stub.fill(path, [DAY, NEXT])
    assert result.added == 2 and not result.reasons
    assert [m for m, _ in stub.requests].count("GetCandles") == 1
    assert [m for m, _ in stub.requests].count("GetAccruedInterests") == 1
    assert stub.requests[-1][1]["instrumentId"] == UID
    book = ClosePrices.read(path).index()
    assert (book[DAY, ISIN].clean_rub, book[DAY, ISIN].accrued_rub) == ("668.8346", "2.408")
    assert (book[NEXT, ISIN].clean_rub, book[NEXT, ISIN].accrued_rub) == ("477.739", "0")


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "off_market",
        "incomplete",
        "duplicate",
        "negative",
        "naive",
        "nkd",
        "nominal",
        "double_nkd",
        "no_nkd",
    ],
)
def test_no_carried_prices_or_invented_accrual(tmp_path, case):
    path = tmp_path / "quotes.json"
    stub = Stub("bond")
    cs = stub.responses["GetCandles"]["candles"]
    nk = stub.responses["GetAccruedInterests"]["accruedInterests"]
    if case == "missing":
        cs.pop()
    elif case == "off_market":
        cs[1]["candleSourceType"] = "CANDLE_SOURCE_DEALER"
    elif case == "incomplete":
        cs[1]["isComplete"] = False
    elif case == "duplicate":
        cs.append(candle(NEXT))
    elif case == "negative":
        cs[1]["close"] = q(-1)
    elif case == "naive":
        cs[1]["time"] = str(NEXT)
    elif case == "nkd":
        nk[1].pop("value")
    elif case == "nominal":
        nk[1]["nominal"] = q(0)
    elif case == "double_nkd":
        nk.append(accrued(NEXT))
    elif case == "no_nkd":
        nk.pop()
    result = stub.fill(path, [NEXT])
    assert result.missing == 1 and sum(result.reasons.values()) == 1
    assert not path.exists()


@pytest.mark.parametrize(
    "case",
    [
        "usd",
        "bond_usd",
        "face_usd",
        "initial_usd",
        "uid",
        "bond_isin",
        "isin",
        "ambiguous",
        "wrong_exchange",
        "kind_conflict",
        "truncated",
    ],
)
def test_incompatible_instrument_never_writes(tmp_path, case):
    path = tmp_path / "quotes.json"
    stub = Stub("bond")
    ref = stub.responses["GetInstrumentBy"]["instrument"]
    bond = stub.responses["BondBy"]["instrument"]
    if case == "usd":
        ref["currency"] = "usd"
    elif case == "bond_usd":
        bond["currency"] = "usd"
    elif case == "face_usd":
        bond["nominal"]["currency"] = "usd"
    elif case == "initial_usd":
        bond["initialNominal"] = dict(currency="usd", **q(500))
    elif case == "kind_conflict":
        ref["instrumentKind"] = "INSTRUMENT_TYPE_SHARE"
    elif case == "truncated":
        stub.responses["FindInstrument"]["instruments"] += [
            dict(uid=OTHER, isin="XX0000000002")
        ] * 9
    elif case == "uid":
        ref["uid"] = OTHER
    elif case == "bond_isin":
        bond["isin"] = "XX0000000002"
    elif case == "isin":
        ref.pop("isin")
    elif case == "ambiguous":
        stub.responses["FindInstrument"]["instruments"].append(dict(uid=OTHER, isin=ISIN))
    elif case == "wrong_exchange":
        ref["realExchange"] = "REAL_EXCHANGE_OTC"
    result = stub.fill(path)
    assert result.missing == 1 and result.added == 0
    assert not path.exists()
    assert "GetCandles" not in [m for m, _ in stub.requests]


def test_partial_coverage_preserves_existing_and_unknown(tmp_path):
    path = tmp_path / "quotes.json"
    stub = Stub()
    stub.fill(path)
    book = json.loads(path.read_bytes())
    book["source"] = "Reviewed"
    book["quotes"][0]["clean_rub"] = "40.125"
    path.write_text(json.dumps(book), encoding="utf-8")
    result = stub.fill(path, [DAY, NEXT, DAY - timedelta(days=4)])
    assert (result.added, result.existing, result.missing, result.reasons) == (
        1,
        1,
        1,
        {"missing_close": 1},
    )
    saved = json.loads(path.read_bytes())
    assert saved["quotes"][0] == book["quotes"][0]
    assert "Reviewed" in saved["source"] and "T-Invest" in saved["source"]
    assert len(ClosePrices.read(path).index()) == 2


def test_matured_bond_uses_dated_nominal_and_rub_currency(tmp_path):
    path = tmp_path / "quotes.json"
    stub = Stub("bond")
    stub.responses["BondBy"]["instrument"]["nominal"] = dict(currency="rub", **q(0))
    assert stub.fill(path).added == 1
    assert ClosePrices.read(path).index()[DAY, ISIN].clean_rub == "668.8346"


def test_multi_year_batches_ignore_other_dates_and_future(tmp_path):
    past = DAY - timedelta(days=400)
    path = tmp_path / "quotes.json"
    stub = Stub()
    stub.responses["GetCandles"]["candles"].append(candle(past))
    result = stub.fill(path, [past, DAY, NEXT + timedelta(days=1)])
    assert result.added == 2 and result.reasons == {"invalid_request": 1}
    assert [m for m, _ in stub.requests].count("GetCandles") == 2
    assert [m for m, _ in stub.requests].count("FindInstrument") == 1
    assert set(ClosePrices.read(path).index()) == {(DAY, ISIN), (past, ISIN)}


def test_incompatible_prior_data_not_silently_refreshed(tmp_path):
    path = tmp_path / "quotes.json"
    stub = Stub()
    stub.fill(path)
    book = json.loads(path.read_bytes())
    book["quotes"][0]["kind"] = "bond"
    path.write_text(json.dumps(book), encoding="utf-8")
    stub.requests.clear()
    with pytest.raises(ValueError):
        stub.fill(path)
    assert not stub.requests and json.loads(path.read_bytes()) == book


def test_abort_if_updated_file_exceeds_reader_limit(tmp_path, monkeypatch):
    path = tmp_path / "quotes.json"
    stub = Stub()
    stub.fill(path)
    saved = path.read_bytes()
    monkeypatch.setattr(statement_prices, "_LIMIT", len(saved))
    with pytest.raises(ValueError):
        stub.fill(path, [NEXT])
    assert path.read_bytes() == saved


def test_network_or_token_errors_are_local_and_quiet(tmp_path, caplog):
    path = tmp_path / "quotes.json"
    stub = Stub()
    stub.fill(path)
    saved = path.read_bytes()
    with caplog.at_level(logging.WARNING):
        stub.status = 429
        assert stub.fill(path, [NEXT]).reasons == {"network": 1}
        assert stub.fill(path, [NEXT], token=None).reasons == {"token_unavailable": 1}
    assert all(t not in caplog.text for t in (UID, ISIN, TOKEN))
    assert path.read_bytes() == saved


def test_provider_outage_counts_only_still_pending_requests(tmp_path):
    path = tmp_path / "quotes.json"
    stub = Stub()

    def find_then_fail(request):
        if stub.requests:
            return httpx2.Response(429, json={})
        return stub(request)

    needs = {(DAY, "AA0000000001"), (DAY, ISIN), (NEXT, ISIN), (DAY, "YY0000000001")}
    with httpx2.Client(
        transport=httpx2.MockTransport(find_then_fail), base_url="https://example.invalid/rest"
    ) as http:
        with TInvestClient(token=TOKEN, client=http, clock=lambda: NEXT) as client:
            result = fill_missing(client, path, needs)
    assert result.missing == 4
    assert result.reasons == {"identity_unavailable": 1, "network": 3}
    assert not path.exists()


def test_refuse_malformed_cache_and_unexpected_paths_before_network(tmp_path):
    path = tmp_path / "quotes.json"
    path.write_bytes(b'{"version":"bad"}')
    stub = Stub()
    for invalid in (path, path.with_suffix(".env"), path.relative_to(tmp_path)):
        with pytest.raises(ValueError):
            stub.fill(invalid)
    assert path.read_bytes() == b'{"version":"bad"}'
    assert not stub.requests


def test_preserve_concurrent_edits_and_unfinished_writer(tmp_path):
    path = tmp_path / "quotes.json"
    other = tmp_path / "quotes.json.part"
    stub = Stub()
    other.write_bytes(b"writer")
    with pytest.raises(FileExistsError):
        stub.fill(path)
    assert not path.exists() and other.read_bytes() == b"writer"
    other.unlink()
    stub.before_response = lambda: path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        stub.fill(path)
    assert path.read_bytes() == b"{}" and not other.exists()


def test_failed_replace_leaves_original_intact(tmp_path, monkeypatch):
    path = tmp_path / "quotes.json"
    stub = Stub()
    stub.fill(path)
    saved = path.read_bytes()

    def fail(*_):
        raise PermissionError("locked")

    monkeypatch.setattr(statement_prices.os, "replace", fail)
    with pytest.raises(PermissionError):
        stub.fill(path, [NEXT])
    assert path.read_bytes() == saved and not (tmp_path / "quotes.json.part").exists()
