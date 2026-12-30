import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import type { InstrumentReferenceCard } from "../api/instrumentReference";
import { instrumentCardFixture } from "./returns/overallFixtures";
import UiV2ReturnsInstrumentPage from "./UiV2ReturnsInstrumentPage";

const response = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
const referenceCardFixture: InstrumentReferenceCard = {
  instrument: { isin: "RU000A000002", name: "Синтетическая облигация", instrument_type: "bond" },
  identity_status: "unavailable",
  mapping: { state: "unmapped", provider: "t_invest", provider_instrument_id: null },
  status: "unavailable",
  last_checked_at: null,
  last_success_at: null,
  last_changed_at: null,
  source_as_of: null,
  data: {},
  previous_changed_content: {},
  groups: {},
  field_freshness: {},
  coverage: {},
  reason_codes: [],
  events: [],
};
function Location() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <output data-testid="location">
        {location.pathname}
        {location.search}
      </output>
      <button type="button" onClick={() => navigate("/v2/returns/instrument/RU000A000003")}>
        Другой инструмент
      </button>
    </>
  );
}
function setup(
  path: string | { pathname: string; state: { instrumentName: string } },
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  readReference: () => InstrumentReferenceCard = () => referenceCardFixture,
) {
  const fetchImplementation = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://localhost");
      const method = (init?.method ?? "GET").toUpperCase();
      if (method === "GET" && url.pathname.startsWith("/api/instruments/reference/by-isin/")) {
        return Promise.resolve(response(readReference()));
      }
      return fetchImplementation(input, init);
    }),
  );
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Location />
        <Routes>
          <Route path="/v2/returns/instrument/:isin" element={<UiV2ReturnsInstrumentPage />} />
          <Route path="*" element={<p>Вернулись к списку</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
afterEach(() => vi.unstubAllGlobals());

function aggregatedCardFixture() {
  const card = instrumentCardFixture();
  const metric = (value: string | null) => ({
    value,
    status: "supported" as const,
    reason_codes: [],
    assumptions: [],
  });
  const rate = (method: "simple_return" | "xirr") => ({
    ...metric("0.125"),
    method,
    annualized: method === "xirr",
    invested_kopecks: "100000",
    start_date: "2028-01-01",
    end_date: "2030-01-01",
    holding_days: 731,
    weighted_holding_days: "731.00",
  });
  card.aggregate = {
    pnl: metric("12500"),
    realized_result: metric("10000"),
    unrealized_result: metric("2500"),
    current_value: metric("102500"),
    is_open: true,
    position_reason_codes: [],
    simple_return: rate("simple_return"),
    xirr: rate("xirr"),
  };
  return { ...card, aggregate: card.aggregate };
}

test("combined instrument result and split use server totals with explained unknowns", async () => {
  const card = aggregatedCardFixture();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const region = await screen.findByRole("region", { name: "Разложение результата" });
  const total = within(region)
    .getByRole("heading", { name: "Результат за всю историю" })
    .closest("section");
  expect(total).toHaveTextContent("+125 ₽");
  expect(total).toHaveTextContent("Зафиксировано");
  expect(total).toHaveTextContent("+100 ₽");
  expect(total).toHaveTextContent("В цене");
  expect(total).toHaveTextContent("+25 ₽");
  expect(total).toHaveTextContent("+12,5%");
});

test.each(["closed", "unknown", "missing"])(
  "multi-account closure when the last account is %s",
  async (state) => {
    const unknown = state === "unknown";
    const card = aggregatedCardFixture();
    card.aggregate.is_open = unknown ? null : false;
    card.aggregate.current_value.value = unknown ? null : "0";
    card.aggregate.unrealized_result.value = unknown ? null : "0";
    card.aggregate.realized_result.value = "12500";
    card.aggregate.pnl.status = "partial";
    for (const rate of [card.aggregate.simple_return, card.aggregate.xirr]) {
      rate.value = null;
      rate.status = "unavailable";
    }
    card.summary.quantity = { value: "0", partial: false, reason_codes: [] };
    for (const account of card.accounts) {
      if (!account.detail || !account.clean) throw new Error("Missing synthetic account");
      account.clean.is_open = false;
      account.detail.closing_quantity = "0";
      account.detail.analysis.closing.quantity = null;
      account.detail.analysis.coverage.quantity.complete = false;
    }
    const other = card.accounts[1];
    if (unknown && other.clean && other.detail) {
      other.clean.is_open = null;
      other.clean.closing_value = { ...other.clean.closing_value, value: "0" };
      other.clean.current_value = {
        ...other.clean.closing_value,
        value: null,
        status: "unavailable",
        reason_codes: ["snapshot_return_quantity_conflict"],
      };
      other.detail.closing_quantity = null;
      card.summary.quantity.partial = true;
    }
    addIsinSummary(card);
    if (state === "missing") card.isin_summary?.account_refs.push("source-account-3");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(card)),
    );
    setup("/v2/returns/instrument/RU000A000002");
    const result = await screen.findByRole("region", { name: "Позиции и результат по счетам" });
    if (unknown) {
      const accounts = within(result).getByRole("table", { name: "Инструмент по счетам" });
      const value = accounts.querySelector("tbody tr:nth-child(2) td:nth-child(3)");
      expect(value).toHaveTextContent("—");
      expect(value).not.toHaveAttribute("title");
    }
    if (state !== "closed") {
      expect(result).toHaveTextContent("Не по всем счетам подтверждён остаток");
      expect(result).not.toHaveTextContent("Позиция закрыта");
    } else {
      expect(result).toHaveTextContent("Позиция закрыта по всем счетам");
      expect(result).not.toHaveTextContent("Не по всем счетам подтверждён остаток");
    }
  },
);

test("a linked account keeps its catalogue name in the visible calculation-gap explanation", async () => {
  const card = instrumentCardFixture();
  const account = card.accounts[0];
  account.label = "Выписка SYNTH-CONTRACT-99";
  account.account_link = {
    source_account_id: "SYNTH-CONTRACT-99",
    financial_account_id: 11,
    account_type: "brokerage",
    label: "Учебный счёт Л",
    status: "linked",
    reason_codes: [],
  };
  account.included = false;
  account.detail = null;
  account.clean = null;
  account.reason_codes = ["missing_endpoint"];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string) =>
      response(
        new URL(input, "http://localhost").pathname === "/api/accounts"
          ? [{ id: 11, name: "Учебный счёт Л" }]
          : card,
      ),
    ),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  expect(await screen.findByText(/Счёт: Учебный счёт Л/)).toBeVisible();
  expect(screen.queryByText(/Счёт: Выписка SYNTH-CONTRACT-99/)).toBeNull();
});

test("the relocated Refresh keeps the shell's global cache invalidation", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["accounts"], []);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(instrumentCardFixture())),
  );
  setup("/v2/returns/instrument/RU000A000002", client);
  await screen.findByRole("heading", { name: "Результат за всю историю" });
  const refresh = screen.getByRole("button", { name: "Обновить" });
  await waitFor(() => expect(refresh).not.toBeDisabled());
  fireEvent.click(refresh);
  await waitFor(() => expect(client.getQueryState(["accounts"])?.isInvalidated).toBe(true));
  await screen.findByRole("heading", { name: "Результат за всю историю" });
});

test("uses the canonical server short name after the navigation hint", async () => {
  const card = instrumentCardFixture();
  card.name = "Полное учебное название ПАО ао";
  card.short_name = "Короткое имя";
  let finish: (response: Response) => void = () => {
    throw new Error("Request not started");
  };
  const fetch = vi.fn(
    () =>
      new Promise<Response>((resolve) => {
        finish = resolve;
      }),
  );
  vi.stubGlobal("fetch", fetch);
  setup({
    pathname: "/v2/returns/instrument/RU000A000002",
    state: { instrumentName: "Короткое имя" },
  });
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Короткое имя");
  await waitFor(() => expect(fetch).toHaveBeenCalled());
  await act(async () => finish(response(card)));
  await screen.findByRole("heading", { name: "Результат за всю историю" });
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Короткое имя");
  expect(screen.queryByText(/Полное учебное название ПАО ао/)).toBeNull();
  expect(screen.getAllByText("RU000A000002", { exact: false }).length).toBeGreaterThan(0);
});

function addIsinSummary(card: ReturnType<typeof instrumentCardFixture>) {
  card.accounts[0].ai_account_ref = "source-account-1";
  card.accounts[1].ai_account_ref = "source-account-2";
  const part = (value: string) => ({ value, known_kopecks: value, exclusions: [] });
  card.isin_summary = {
    account_refs: ["source-account-1", "source-account-2"],
    period_start: "2030-04-30",
    period_end: "2030-05-31",
    valuation_date: "2030-05-31",
    current_value: part("12401"),
    coupons: part("0"),
    dividends: part("301"),
    payouts: part("301"),
    total_result: {
      value: null,
      known_kopecks: "503",
      exclusions: [{ account_ref: "source-account-2", reason_codes: ["clean_trades_incomplete"] }],
    },
  };
  return card.isin_summary;
}

function payoutCardFixture() {
  const card = instrumentCardFixture();
  const summary = addIsinSummary(card);
  for (const [i, account] of card.accounts.entries()) {
    const clean = account.clean;
    if (!clean) throw new Error("Missing synthetic account");
    account.period = card.accounts[0].period;
    account.detail = null;
    clean.opening_date = "2030-04-30";
    clean.closing_date = "2030-05-31";
    clean.coupons.value = "0";
    clean.dividends.value = clean.payouts.value = i ? "479" : "725";
    clean.payouts.status = "supported";
  }
  card.summary.coupons.value = "0";
  card.summary.dividends.value = card.summary.payouts.value = "1204";
  summary.dividends.value = summary.dividends.known_kopecks = "1204";
  summary.payouts.value = summary.payouts.known_kopecks = "1204";
  summary.total_result = { value: "800", known_kopecks: "800", exclusions: [] };
  return { card, summary };
}

async function openIsinTotals(card: ReturnType<typeof instrumentCardFixture>) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A");
  const toggle = await screen.findByText("Итого по всем счетам");
  fireEvent.click(toggle);
  return within(toggle.closest("details") as HTMLElement);
}

test("all-account result includes statement payouts once even when the journal starts later", async () => {
  const { card, summary } = payoutCardFixture();
  for (const part of [summary.dividends, summary.payouts]) {
    part.value = null;
    part.known_kopecks = "301";
    part.exclusions = [
      { account_ref: "source-account-2", reason_codes: ["booked_income_incomplete"] },
    ];
  }
  const totals = await openIsinTotals(card);
  expect(totals.getByText("Результат с выплатами").parentElement).toHaveTextContent("8 ₽");
  const statements = totals.getByText("Выплаты по выпискам").parentElement;
  expect(statements).toHaveTextContent("Дивиденды 12,04");
  expect(statements).not.toHaveTextContent("3,01");
  const journal = totals.getByText("Подтверждено в журнале").parentElement;
  expect(journal).toHaveTextContent("Дивиденды 3,01 ₽ · известная часть");
  expect(journal).toHaveTextContent("Купоны 0 ₽");
  expect(totals.getAllByText(/12,04/)).toHaveLength(1);
  expect(totals.getAllByText(/3,01/)).toHaveLength(1);
  expect(totals.getByText(/Учебный счёт Б — выплаты сверены не полностью/)).toBeVisible();
  expect(totals.getByText(/Выплаты по выпискам уже входят в результат/)).toBeVisible();
});

test("equal complete statement and journal coverage needs only one breakdown", async () => {
  const { card, summary } = payoutCardFixture();
  summary.account_refs.reverse();
  const clean = card.accounts[1].clean;
  if (!clean) throw new Error("Missing synthetic account");
  clean.pnl.status = "provisional";
  const totals = await openIsinTotals(card);
  expect(totals.getByText("Результат с выплатами").parentElement).toHaveTextContent("8 ₽ · оценка");
  expect(totals.getByText("Выплаты по выпискам").parentElement).toHaveTextContent(
    "Дивиденды 12,04",
  );
  expect(totals.queryByText("Подтверждено в журнале")).toBeNull();
  expect(totals.getByText(/Суммы в журнале совпадают/)).toBeVisible();
});

test("a missing valuation does not turn confirmed statement payouts into partial amounts", async () => {
  const { card, summary } = payoutCardFixture();
  const clean = card.accounts[1].clean;
  if (!clean) throw new Error("Missing synthetic account");
  clean.pnl.value = null;
  clean.pnl.status = "unavailable";
  summary.total_result.value = null;
  for (const key of ["pnl", "payouts", "dividends", "coupons"] as const)
    card.summary[key].reason_codes = ["clean_partial_result"];
  const totals = await openIsinTotals(card);
  const statements = totals.getByText("Выплаты по выпискам").parentElement;
  expect(statements).toHaveTextContent("Дивиденды 12,04 ₽");
  expect(statements).not.toHaveTextContent("известная часть");
  expect(totals.queryByText("Подтверждено в журнале")).toBeNull();
  expect(totals.queryByText(/уже входят в результат/)).toBeNull();
  expect(totals.getByText(/Суммы в журнале совпадают/)).toBeVisible();
});

test("an equal journal subtotal is still partial when a booking is missing", async () => {
  const { card, summary } = payoutCardFixture();
  const clean = card.accounts[0].clean;
  if (!clean) throw new Error("Missing synthetic account");
  clean.coupons.value = "300";
  clean.dividends.value = "425";
  clean.dividends.status = clean.payouts.status = "provisional";
  card.summary.coupons.value = summary.coupons.value = summary.coupons.known_kopecks = "300";
  card.summary.dividends.value = summary.dividends.known_kopecks = "904";
  summary.dividends.value = summary.payouts.value = null;
  summary.total_result.value = null;
  const totals = await openIsinTotals(card);
  const statements = totals.getByText("Выплаты по выпискам").parentElement;
  expect(statements).toHaveTextContent("12,04 ₽ · оценка");
  expect(statements).toHaveTextContent("Купоны 3 ₽");
  expect(statements).toHaveTextContent("Дивиденды 9,04 ₽ · оценка");
  const journal = totals.getByText("Подтверждено в журнале").parentElement;
  expect(journal).toHaveTextContent("12,04 ₽ · известная часть");
  expect(totals.queryByText(/уже входят в результат|Суммы в журнале совпадают/)).toBeNull();
});

test("known zero, incomplete zero and unknown remain distinct even with equal subtotals", async () => {
  const { card, summary } = payoutCardFixture();
  for (const account of card.accounts) {
    const clean = account.clean;
    if (!clean) throw new Error("Missing synthetic account");
    clean.coupons.value = null;
    clean.coupons.status = "unavailable";
    clean.dividends.value = clean.payouts.value = "0";
    clean.dividends.status = clean.payouts.status = "partial";
  }
  card.summary.coupons.value = null;
  card.summary.dividends.value = card.summary.payouts.value = "0";
  summary.dividends.value = summary.payouts.value = null;
  summary.dividends.known_kopecks = summary.payouts.known_kopecks = "0";
  summary.total_result.value = null;
  const totals = await openIsinTotals(card);
  const statements = totals.getByText("Выплаты по выпискам").parentElement;
  expect(statements).toHaveTextContent("Дивиденды 0 ₽ · известная часть");
  expect(statements).toHaveTextContent("Купоны Неизвестно");
  const journal = totals.getByText("Подтверждено в журнале").parentElement;
  expect(journal).toHaveTextContent("Купоны 0 ₽");
  expect(journal).toHaveTextContent("Дивиденды 0 ₽ · известная часть");
  expect(totals.queryByText(/уже входят в результат/)).toBeNull();
});

test.each(["period", "account", "duplicate"])(
  "the statement aggregate is not attributed to a different ISIN %s scope",
  async (mismatch) => {
    const { card, summary } = payoutCardFixture();
    if (mismatch === "period") summary.period_start = "2030-03-31";
    if (mismatch === "account") summary.account_refs[1] = "snapshot-account-3";
    if (mismatch === "duplicate") card.accounts[1].ai_account_ref = "source-account-1";
    const totals = await openIsinTotals(card);
    expect(totals.queryByText("Выплаты по выпискам")).toBeNull();
    expect(totals.getByText("Подтверждено в журнале").parentElement).toHaveTextContent("12,04");
    expect(totals.queryByText(/уже входят в результат|Суммы в журнале совпадают/)).toBeNull();
  },
);

test("ISIN totals preserve selected scope and show a monthly execution gap", async () => {
  const card = instrumentCardFixture();
  addIsinSummary(card);
  card.accounts[0].reconciliation = {
    period_start: "2030-05-01",
    period_end: "2030-05-31",
    snapshot_date: "2030-06-05",
    opening_quantity: "1",
    purchases_quantity: "1",
    sales_quantity: "1",
    non_trade_change: "0",
    expected_quantity: "1",
    closing_quantity: "1",
    closing_basis: "statement",
    quantity_matches: true,
    recorded_value_kopecks: "9321",
    return_value_kopecks: null,
    return_value_date: "2030-05-31",
    last_purchase_date: "2030-05-04",
    history_start: "2030-04-30",
    history_end: "2030-05-31",
    reason_codes: ["incomplete_source_coverage", "snapshot_after_period"],
    executions: [
      {
        execution_ref: "execution-1",
        execution_date: "2030-05-12",
        settlement_date: "2030-05-14",
        delivery_date: "2030-05-14",
        side: "buy",
        quantity: "1",
        return_status: "unavailable",
        purchase_ref: null,
        remaining_quantity: null,
        reason_codes: ["accepted_execution_missing_from_source"],
      },
      {
        execution_ref: "execution-2",
        execution_date: "2030-05-31",
        settlement_date: null,
        delivery_date: null,
        side: "buy",
        quantity: "3",
        return_status: "pending",
        purchase_ref: null,
        remaining_quantity: null,
        reason_codes: ["awaiting_settlement"],
      },
    ],
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  const url =
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31";
  setup(url);
  const toggle = await screen.findByText("Итого по всем счетам");
  const all = toggle.closest("details");
  expect(all).not.toHaveAttribute("open");
  expect(screen.getByRole("link", { name: "Учебный счёт А" })).toBeVisible();
  expect(screen.queryByRole("link", { name: "Учебный счёт Б" })).toBeNull();
  fireEvent.click(toggle);
  expect(all).toHaveTextContent("Учебный счёт А, Учебный счёт Б");
  expect(all).toHaveTextContent("124,01");
  expect(all).toHaveTextContent("5,03");
  expect(all).toHaveTextContent("известная часть");
  expect(all).toHaveTextContent("подтверждены не все сделки");
  fireEvent.click(toggle);
  expect(screen.getByTestId("location")).toHaveTextContent(url);
  expect(screen.getByText("Выбранный счёт · 30.04.2030 – 31.05.2030")).toBeVisible();
  fireEvent.click(screen.getByText("Сверить исполнения и остаток за месяц"));
  expect(screen.getByText(/01.05.2030 – 31.05.2030 · Выписки/)).toBeVisible();
  expect(screen.getByText(/Стоимость по снимку на 05.06.2030/)).toBeVisible();
  const table = screen.getByRole("table", { name: "Учёт исполнений в доходности" });
  expect(table).toHaveTextContent("12.05.2030");
  expect(table).toHaveTextContent("№1");
  expect(table).toHaveTextContent("Остаток покупки на 31.05.2030");
  expect(screen.getByText(/в истории выписок есть пропуски/)).toBeVisible();
  expect(table).toHaveTextContent("нет в выписке для расчёта");
  expect(table).toHaveTextContent("Ожидает расчётов, в остаток и результат не входит");
  expect(table).not.toHaveTextContent("accepted_execution_missing_from_source");
  expect(screen.getByText(/Последняя учтённая покупка 04.05.2030/)).toBeVisible();
});

test("selected scope and exact period show only that account's known return", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(instrumentCardFixture())),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
  expect(screen.getByText("Выбранный счёт · 30.04.2030 – 31.05.2030")).toBeVisible();
  const result = screen
    .getByRole("heading", { name: "Результат за всю историю" })
    .closest("section");
  expect(result).toHaveTextContent("+12 ₽");
  expect(result).not.toHaveTextContent("+8 ₽");
  const accounts = within(screen.getByRole("region", { name: "Позиции и результат по счетам" }));
  expect(accounts.getByRole("link", { name: "Учебный счёт А" })).toBeVisible();
  expect(accounts.queryByText("Учебный счёт Б")).toBeNull();
});

test("known trade amounts stay visible when the result is unavailable", async () => {
  const card = instrumentCardFixture();
  const clean = card.accounts[0].clean;
  if (!clean) throw new Error("missing synthetic clean data");
  clean.pnl.value = clean.known_result.value = clean.valuation_and_trades.value = null;
  clean.buys = {
    value: "100000",
    status: "partial",
    reason_codes: ["clean_trades_incomplete"],
    assumptions: [],
  };
  clean.sells = { value: "0", status: "supported", reason_codes: [], assumptions: [] };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const facts = within(await screen.findByRole("region", { name: "Известные суммы сделок" }));
  expect(facts.queryByText("Учебный счёт А")).toBeNull();
  expect(facts.getByText(/Покупки:/)).toHaveTextContent("1 000");
  expect(facts.getByText("Включены не все операции.")).toBeVisible();
  expect(facts.getByText(/Продажи:/)).toHaveTextContent("0");
  expect(facts.getByText(/сами по себе не являются доходностью/)).toBeVisible();
  expect(facts.queryByText("Учебный счёт Б")).toBeNull();
});

test("known trades stay visible beside a partial payout result and retain assumptions", async () => {
  const card = instrumentCardFixture();
  const clean = card.accounts[0].clean;
  if (!clean) throw new Error("missing synthetic clean data");
  clean.pnl.value = null;
  clean.known_result = {
    value: "8700",
    status: "partial",
    reason_codes: ["clean_trades_incomplete"],
    assumptions: [],
  };
  clean.buys = {
    value: "100000",
    status: "provisional",
    reason_codes: [],
    assumptions: ["trade_face_value_missing"],
  };
  clean.sells = {
    value: null,
    status: "unavailable",
    reason_codes: ["clean_trades_incomplete"],
    assumptions: [],
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const facts = within(await screen.findByRole("region", { name: "Известные суммы сделок" }));
  expect(facts.getByText(/Покупки · оценка:/)).toHaveTextContent("1 000");
  expect(facts.getByText(/номинал/i)).toBeVisible();
  expect(facts.queryByText(/Продажи:/)).toBeNull();
});

test("selected account shows supported purchase price changes and true zero", async () => {
  const card = instrumentCardFixture();
  if (!card.accounts[0].clean || !card.accounts[1].clean)
    throw new Error("missing synthetic clean data");
  card.accounts[0].purchases = [
    {
      id: "synthetic-a",
      date: "2030-05-01",
      settlement_date: "2030-05-01",
      quantity: "1",
      remaining_quantity: "1",
      cost_kopecks: "10000",
      sale_proceeds_kopecks: "0",
      value_kopecks: "15000",
      price_result_kopecks: "5000",
      return_fraction: "0.5",
      status: "supported",
      reason_codes: [],
    },
    {
      id: "synthetic-b",
      date: "2030-05-02",
      settlement_date: "2030-05-02",
      quantity: "1",
      remaining_quantity: "1",
      cost_kopecks: "15000",
      sale_proceeds_kopecks: "0",
      value_kopecks: "15000",
      price_result_kopecks: "0",
      return_fraction: "0",
      status: "supported",
      reason_codes: [],
    },
  ];
  card.accounts[1].purchases = [
    {
      id: "synthetic-c",
      date: "2030-05-03",
      settlement_date: "2030-05-03",
      quantity: "1",
      remaining_quantity: "1",
      cost_kopecks: "20000",
      sale_proceeds_kopecks: "0",
      value_kopecks: "15000",
      price_result_kopecks: "-5000",
      return_fraction: "-0.25",
      status: "supported",
      reason_codes: [],
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  expect(region.getByText("Учебный счёт А")).toBeVisible();
  expect(region.queryByText("Учебный счёт Б")).toBeNull();
  expect(region.getAllByText(/150 ₽/).length).toBeGreaterThan(0);
  expect(region.getByText("0 ₽")).toBeVisible();
  expect(region.getByText(/самым ранним покупкам \(FIFO\)/)).toBeVisible();
});

const purchaseFixture = {
  id: "settled-buy",
  date: "2030-05-01",
  settlement_date: "2030-05-02",
  holding_days: { start_date: "2030-05-03", minimum: 7, maximum: 28 },
  quantity: "2",
  remaining_quantity: "1",
  cost_kopecks: "10000",
  sale_proceeds_kopecks: "4900",
  value_kopecks: "5000",
  price_result_kopecks: "-100",
  return_fraction: "-0.01",
  status: "supported" as const,
  reason_codes: [],
  total: {
    status: "supported" as const,
    reason: null,
    payout_kopecks: "525",
    buy_fee_kopecks: "11",
    sell_fee_kopecks: "12",
    result_kopecks: "402",
    return_fraction: "0.0401558",
  },
};

test("purchase results compare price with total and open only the chosen account's details", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = [purchaseFixture];
  card.accounts[1].purchases = [
    {
      ...purchaseFixture,
      date: "2030-04-12",
      settlement_date: "2030-04-14",
      holding_days: { start_date: "2030-04-15", minimum: 21, maximum: 21 },
      total: {
        ...purchaseFixture.total,
        payout_kopecks: "123",
        result_kopecks: "0",
        return_fraction: "0",
      },
    },
  ];
  const fetchCard = vi.fn(async () => response(card));
  vi.stubGlobal("fetch", fetchCard);
  setup("/v2/returns/instrument/RU000A000002");
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  const [first, second] = region.getAllByRole("table").map((element) => within(element));
  const route = screen.getByTestId("location").textContent;
  fireEvent.click(screen.getByRole("button", { name: "Доходность покупок" }));
  expect(screen.getByRole("region", { name: "Результат сохранённых покупок" })).toHaveFocus();
  expect(screen.getByTestId("location").textContent).toBe(route);
  expect(region.getByText(/Итог за срок учитывает выплаты и комиссии сделок/)).toBeVisible();
  const expand = first.getByRole("button", { name: /Расчёт.*Учебный счёт А/ });
  expect(first.getByText("−1,0%")).toBeVisible();
  expect(expand).toHaveTextContent("+4 ₽");
  expect(expand).toHaveTextContent("+4,0% за 7–28 дней");
  expect(expand).toHaveAccessibleName(/за 7–28 дней/);
  expect(first.getByText("за 7–28 дней")).toHaveAttribute(
    "title",
    "С поставки 03.05.2030 до выбытия каждой части или оценки остатка",
  );
  expect(expand.closest("td")).toHaveAttribute("data-tone", "positive");
  expect(second.getByRole("button")).toHaveTextContent("0 ₽");
  expect(second.getByRole("button")).toHaveTextContent("0,0% за 21 день");
  expect(region.queryByText(/дневные комиссии счёта/)).toBeNull();
  expect(region.queryByText("Дивиденды")).toBeNull();
  const count = fetchCard.mock.calls.length;
  fireEvent.click(expand);
  expect(expand).toHaveAttribute("aria-expanded", "true");
  expect(first.getByText("Дивиденды").parentElement).toHaveTextContent("5,25 ₽");
  expect(first.getByText("Комиссия покупки").parentElement).toHaveTextContent("0,11 ₽");
  expect(first.getByText("Комиссия продажи").parentElement).toHaveTextContent("0,12 ₽");
  expect(first.getByText(/подтверждённые комиссии сделок/)).toHaveTextContent(
    /Общие и дневные комиссии счёта не делим между покупками.*тариф с дневной комиссией может казаться выгоднее/,
  );
  expect(first.getByText(/4,02 ₽/)).toHaveTextContent("+4,02 ₽ · 4,02%");
  expect(second.queryByText("Дивиденды")).toBeNull();
  fireEvent.click(expand);
  expect(first.queryByText("Дивиденды")).toBeNull();
  expect(fetchCard).toHaveBeenCalledTimes(count);
});

test("bond purchases keep coupons and unavailable totals distinct from price moves", async () => {
  const card = instrumentCardFixture("RU000A000003");
  card.kind = "bond";
  card.accounts[0].purchases = [
    purchaseFixture,
    ...(["rights", "commission", "history", "valuation"] as const).map((reason) => ({
      ...purchaseFixture,
      id: reason,
      holding_days:
        reason === "history" || reason === "valuation" ? null : purchaseFixture.holding_days,
      total: {
        status: "unavailable" as const,
        reason,
        payout_kopecks: null,
        buy_fee_kopecks: reason === "rights" ? "11" : null,
        sell_fee_kopecks: reason === "rights" ? "0" : null,
        result_kopecks: null,
        return_fraction: null,
      },
    })),
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000003");
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  expect(region.getAllByText("−1,0%")).toHaveLength(5);
  expect(region.getAllByText("Срок неизвестен")).toHaveLength(2);
  expect(region.getAllByText("за 7–28 дней")).toHaveLength(3);
  fireEvent.click(region.getByRole("button", { name: /Расчёт/ }));
  expect(region.getByText("Купоны").parentElement).toHaveTextContent("5,25 ₽");
  const buttons = region.getAllByRole("button", { name: /Почему нет итога/ });
  expect(buttons).toHaveLength(4);
  for (const button of buttons) {
    expect(button).toHaveTextContent("—");
    expect(button).not.toHaveTextContent("0 ₽");
    fireEvent.click(button);
  }
  for (const reason of [
    /право на выплату/,
    /комиссию по сделке/,
    /истории операций/,
    /оценки оставшихся/,
  ])
    expect(region.getByText(reason)).toBeVisible();
  const detail = within(region.getByText(/право на выплату/).closest("td") as HTMLElement);
  expect(detail.getByText("Купоны").parentElement).toHaveTextContent("—");
  expect(detail.getByText("Комиссия покупки").parentElement).toHaveTextContent("0,11 ₽");
  expect(detail.getByText("Комиссия продажи").parentElement).toHaveTextContent("0 ₽");
  expect(detail.queryByText("Итог за срок")).toBeNull();
});

test("an amount without a rate retains its own meaning for a fund", async () => {
  const card = instrumentCardFixture();
  card.kind = "fund";
  card.accounts[0].purchases = [
    {
      ...purchaseFixture,
      remaining_quantity: "2",
      holding_days: { start_date: "2030-05-31", minimum: 0, maximum: 0 },
      cost_kopecks: "0",
      sale_proceeds_kopecks: "0",
      value_kopecks: "10000",
      price_result_kopecks: "10000",
      return_fraction: null,
      total: {
        status: "supported",
        reason: null,
        payout_kopecks: "0",
        buy_fee_kopecks: "0",
        sell_fee_kopecks: "0",
        result_kopecks: "10000",
        return_fraction: null,
      },
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  const toggle = region.getByRole("button", { name: /Расчёт/ });
  expect(toggle).toHaveTextContent("+100 ₽");
  expect(toggle).toHaveTextContent("за 0 дней");
  expect(toggle).not.toHaveTextContent("%");
  fireEvent.click(toggle);
  expect(region.getByText("Выплаты").parentElement).toHaveTextContent("0 ₽");
  expect(region.getByText("Комиссия покупки").parentElement).toHaveTextContent("0 ₽");
  expect(region.getByText("Комиссия продажи").parentElement).toHaveTextContent("0 ₽");
  expect(region.getByText(/дневные комиссии счёта/)).toBeVisible();
  expect(region.getByText(/без процента/)).toBeVisible();
});

test("a shared gap explains the entire account once without repeating unavailable controls", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = Array.from({ length: 8 }, (_, i) => ({
    ...purchaseFixture,
    id: `lot-${i}`,
    total: {
      status: "unavailable",
      reason: "rights",
      payout_kopecks: null,
      buy_fee_kopecks: null,
      sell_fee_kopecks: null,
      result_kopecks: null,
      return_fraction: null,
    },
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  fireEvent.click(region.getByRole("button", { name: "Показать все 8" }));
  expect(screen.queryByRole("button", { name: "Доходность покупок" })).toBeNull();
  expect(screen.getByRole("button", { name: "К покупкам" })).toBeVisible();
  expect(region.getByText(/право на выплату/)).toBeVisible();
  expect(region.getAllByText("−1,0%")).toHaveLength(8);
  expect(region.getAllByText("за 7–28 дней")).toHaveLength(8);
  expect(region.queryByRole("button", { name: /Почему нет итога/ })).toBeNull();
  expect(region.queryByText(/Нажми на итог/)).toBeNull();
});

test("a shared gap keeps the known amounts accessible for each purchase", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = ["525", "0", null].map((payout, i) => ({
    ...purchaseFixture,
    id: `lot-${i}`,
    total: {
      status: "unavailable",
      reason: "commission",
      payout_kopecks: payout,
      buy_fee_kopecks: null,
      sell_fee_kopecks: null,
      result_kopecks: null,
      return_fraction: null,
    },
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  const buttons = region.getAllByRole("button", { name: /Детали покупки/ });
  expect(buttons).toHaveLength(2);
  for (const button of buttons) fireEvent.click(button);
  expect(region.getByText(/комиссию по сделке/)).toBeVisible();
  expect(region.getByText(/изменение без выплат и комиссий/)).toBeVisible();
  expect(region.getAllByText("Дивиденды")[0].parentElement).toHaveTextContent("5,25 ₽");
  expect(region.getAllByText("Дивиденды")[1].parentElement).toHaveTextContent("0 ₽");
  for (const fee of region.getAllByText(/Комиссия покупки|Комиссия продажи/))
    expect(fee.parentElement).toHaveTextContent("—");
  expect(region.getAllByText(/дневные комиссии счёта/)).toHaveLength(2);
  expect(region.getAllByText("−1,0%")).toHaveLength(3);
});

test("closed purchase remains visible when the open purchase has no valuation", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = [
    {
      id: "a",
      date: "2030-05-01",
      settlement_date: "2030-05-02",
      quantity: "1",
      remaining_quantity: "0",
      cost_kopecks: "10000",
      sale_proceeds_kopecks: "18000",
      value_kopecks: "0",
      price_result_kopecks: "8000",
      return_fraction: "0.8",
      status: "supported",
      reason_codes: [],
    },
    {
      id: "b",
      date: "2030-05-03",
      settlement_date: "2030-05-04",
      quantity: "1",
      remaining_quantity: "1",
      cost_kopecks: "20000",
      sale_proceeds_kopecks: "0",
      value_kopecks: null,
      price_result_kopecks: null,
      return_fraction: null,
      status: "partial",
      reason_codes: ["closing_value_unknown"],
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  expect(region.getByText("+80 ₽")).toBeVisible();
  expect(region.getByText("+80,0%")).toBeVisible();
  expect(region.getAllByText("—", { exact: false }).length).toBeGreaterThan(0);
  expect(region.getByText("Данные неполные")).toBeVisible();
});

test("unclassified account activity leaves observed purchase cost visible as partial", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = [
    {
      id: "observed-buy",
      date: "2030-05-01",
      settlement_date: "2030-05-02",
      quantity: "1",
      remaining_quantity: null,
      cost_kopecks: "10000",
      sale_proceeds_kopecks: null,
      value_kopecks: null,
      price_result_kopecks: null,
      return_fraction: null,
      status: "partial",
      reason_codes: ["purchase_allocation_unproven"],
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  expect(region.getByText("100 ₽")).toBeVisible();
  expect(region.getByText("Данные неполные")).toBeVisible();
  expect(region.queryByText("+80 ₽")).toBeNull();
});

test("bond purchase keeps a provisional result without a face value warning", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = [
    {
      id: "bond-buy",
      date: "2030-05-01",
      settlement_date: "2030-05-02",
      quantity: "1",
      remaining_quantity: "0",
      cost_kopecks: "100000",
      sale_proceeds_kopecks: "101000",
      value_kopecks: "0",
      price_result_kopecks: "1000",
      return_fraction: "0.01",
      status: "partial",
      reason_codes: ["trade_face_value_missing"],
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  expect(region.getByText("+10 ₽")).toBeVisible();
  expect(region.queryByText("Номинал не подтверждён")).not.toBeInTheDocument();
  expect(region.getByText("Данные неполные")).toBeVisible();
});

test("account-level note does not mark each purchase incomplete", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = [
    {
      id: "bond-buy",
      date: "2030-05-01",
      settlement_date: "2030-05-02",
      quantity: "1",
      remaining_quantity: "0",
      cost_kopecks: "100000",
      sale_proceeds_kopecks: "101000",
      value_kopecks: "0",
      price_result_kopecks: "1000",
      return_fraction: "0.01",
      status: "partial",
      reason_codes: ["account_money_unattributed"],
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  expect(region.getByText("+10 ₽")).toBeVisible();
  expect(region.queryByText("Данные неполные")).not.toBeInTheDocument();
  expect(
    region.getByText(
      "На счёте есть операции без привязки к бумаге: результат по ней может быть неполным.",
    ),
  ).toBeVisible();
});

test("shows known purchase result and explains conflicting NKD", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = [
    {
      id: "bond-buy",
      date: "2030-05-01",
      settlement_date: "2030-05-02",
      quantity: "1",
      remaining_quantity: "0",
      cost_kopecks: "100000",
      sale_proceeds_kopecks: "101000",
      value_kopecks: "0",
      price_result_kopecks: "1000",
      return_fraction: "0.01",
      status: "partial",
      reason_codes: ["source_nkd_conflict"],
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  expect(region.getByText("+10 ₽")).toBeVisible();
  expect(region.getByText("Расхождение по НКД")).toBeVisible();
  expect(region.getByText("Данные неполные")).toBeVisible();
});

test("same-day buys sold together show both supported price results", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = [
    {
      id: "a",
      date: "2030-05-01",
      settlement_date: "2030-05-03",
      quantity: "1",
      remaining_quantity: "0",
      cost_kopecks: "10000",
      sale_proceeds_kopecks: "15000",
      value_kopecks: "0",
      price_result_kopecks: "5000",
      return_fraction: "0.5",
      status: "supported",
      reason_codes: [],
    },
    {
      id: "b",
      date: "2030-05-01",
      settlement_date: "2030-05-03",
      quantity: "1",
      remaining_quantity: "0",
      cost_kopecks: "20000",
      sale_proceeds_kopecks: "15000",
      value_kopecks: "0",
      price_result_kopecks: "-5000",
      return_fraction: "-0.25",
      status: "supported",
      reason_codes: [],
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(
    await screen.findByRole("region", { name: "Результат сохранённых покупок" }),
  );
  expect(region.getByText("+50 ₽")).toBeVisible();
  expect(region.getByText("−50 ₽")).toBeVisible();
  expect(region.queryByText("Данные неполные")).toBeNull();
});

test("closed statement amount precedes a single known dividend without silently replacing clean P&L", async () => {
  const card = instrumentCardFixture();
  const clean = card.accounts[0].clean;
  if (!clean) throw new Error("synthetic clean fixture missing");
  clean.pnl.value = null;
  clean.known_result.value = "12500";
  clean.historical_result = {
    opening_date: "2030-04-30",
    closing_date: "2030-05-31",
    basis: "closed_from_zero_linked_cash_including_nkd_and_fees",
    known_subtotal: {
      value: "-3456",
      status: "partial",
      reason_codes: ["unallocated_instrument_cost"],
      assumptions: [],
    },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(await screen.findByRole("region", { name: "Разложение результата" }));
  const summary = region.getByRole("heading", { name: /Закрытая позиция/ }).closest("section");
  expect(summary).toHaveTextContent("−34,56 ₽");
  expect(summary).toHaveTextContent("30.04.2030 — 31.05.2030");
  expect(summary).toHaveTextContent("привязанные комиссии");
  expect(summary).not.toHaveTextContent("+125 ₽");
});

test("selected scope shows producer-owned price, payouts and result with redemption included once", async () => {
  const card = instrumentCardFixture();
  const account = card.accounts[0];
  const clean = account.clean;
  if (!clean) throw new Error("synthetic clean fixture missing");
  clean.valuation_and_trades.value = "-5000";
  clean.payouts.value = clean.dividends.value = "12000";
  clean.pnl.value = clean.known_result.value = "7000";
  clean.redemption.value = "10000";
  account.ai_account_ref = "source-account-2";
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(await screen.findByRole("region", { name: "Разложение результата" }));
  expect(
    region.getByRole("heading", { name: "Изменение цены" }).closest("section"),
  ).toHaveTextContent("−50 ₽");
  expect(
    region.getByRole("heading", { name: "Полученные выплаты" }).closest("section"),
  ).toHaveTextContent("+120 ₽");
  expect(
    region.getByRole("heading", { name: "Результат за всю историю" }).closest("section"),
  ).toHaveTextContent("+70 ₽");
  expect(region.getByText(/Учтены переоценка, результат продаж и погашение/)).toBeVisible();
  expect(screen.getByText("В отчёте AI: source-account-2")).not.toBeVisible();
  fireEvent.click(screen.getByText("Проверить результат по счетам"));
  expect(screen.getByText("В отчёте AI: source-account-2")).toBeVisible();
});

test("monthly booked income keeps an explicit remainder even without source payment detail", async () => {
  const card = instrumentCardFixture();
  const account = card.accounts[0];
  account.payout_reconciliation = [
    {
      month: "2030-05",
      kind: "dividend",
      total_kopecks: "17911",
      allocated_kopecks: "15701",
      instrument_kopecks: "8701",
      unallocated_kopecks: "2210",
      reason_codes: ["statement_revision_conflict"],
    },
    {
      month: "2030-05",
      kind: "coupon",
      total_kopecks: "2205",
      allocated_kopecks: "0",
      instrument_kopecks: "0",
      unallocated_kopecks: "2205",
      reason_codes: ["instrument_missing"],
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  fireEvent.click(await screen.findByText(/^Сверка выплат по месяцам ·/));
  const table = within(screen.getByRole("table", { name: "Сверка выплат по месяцам" }));
  expect(
    table.getByRole("row", { name: /05.2030.*Дивиденды.*87,01.*157,01.*22,10.*179,11/ }),
  ).toBeVisible();
  expect(table.getByRole("row", { name: /05.2030.*Купоны.*22,05.*22,05/ })).toBeVisible();
  expect(screen.getAllByText(/Деньги уже учтены/)).toHaveLength(1);
  expect(screen.queryByText(/statement_revision_conflict/)).toBeNull();
});

test("a credited registration dividend is shown once even when the raw event is uncounted", async () => {
  const card = instrumentCardFixture();
  const detail = card.accounts[0].detail;
  if (!detail) throw new Error("missing detail");
  const event = {
    ...detail.analysis.events[0],
    kind: "DIVIDEND" as const,
    counted: false,
    event_key: "synthetic-registration",
    event_date: "2030-05-24",
    net_payout_kopecks: "12345",
    attribution_basis: "registration_scope",
    cash_legs: [
      {
        role: "dividend",
        date: "2030-05-24",
        account_cash_kopecks: "12345",
        instrument_flow_kopecks: "-12345",
        source_references: [],
        ownership: "synthetic-dividend",
      },
    ],
  };
  detail.analysis.events = [event];
  detail.credited_payouts = [
    {
      event_key: `${event.event_key}/0`,
      kind: event.kind,
      event_date: event.event_date,
      net_payout_kopecks: event.net_payout_kopecks,
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  fireEvent.click(await screen.findByText(/^Выплаты ·/));
  const table = within(screen.getByRole("table", { name: "Выплаты инструмента" }));
  expect(table.getAllByRole("row", { name: /24.05.2030.*Дивиденд.*123,45/ })).toHaveLength(1);
  fireEvent.click(screen.getByText("Проверить результат по счетам"));
  expect(screen.queryByText(/В списке зачислений бумаги его нет/)).toBeNull();
  expect(screen.queryByText(/не совпадает с операцией|найдена исходная операция/)).toBeNull();
});

function bondCheckFixture() {
  const card = instrumentCardFixture();
  card.kind = "bond";
  const [account] = card.accounts;
  const detail = account.detail;
  if (!detail?.clean) throw new Error("missing synthetic detail");
  const clean = detail.clean;
  account.clean = clean;
  clean.opening_value.value = "9007199254740993";
  detail.analysis.opening.reported_value_kopecks = detail.analysis.opening.economic_value_kopecks =
    clean.opening_value.value;
  clean.buys.value = "10001";
  clean.sells.value = "9007199254740992";
  clean.redemption.value = "10000";
  clean.valuation_and_trades.value = "-2";
  clean.coupons.value = clean.payouts.value = "125";
  clean.pnl.value = clean.known_result.value = "123";
  const credit = {
    event_key: "coupon",
    kind: "COUPON" as const,
    event_date: "2030-05-16",
    net_payout_kopecks: "125",
  };
  const sale = detail.analysis.events[0];
  sale.native_source_account = "SYNTH-A";
  sale.native_identity = "sale";
  sale.native_trade_amount_kopecks = clean.sells.value;
  sale.accrued_interest_kopecks = "5";
  detail.analysis.events.push({
    ...sale,
    ...credit,
    source_references: ["synthetic-xml", "synthetic-pdf"],
    cash_legs: [
      {
        role: "coupon",
        date: credit.event_date,
        account_cash_kopecks: "125",
        instrument_flow_kopecks: "-125",
        source_references: [],
        ownership: "synthetic",
      },
    ],
  });
  detail.credited_payouts = [{ ...credit, event_key: "coupon/0" }];
  const purchase = {
    ...sale,
    event_key: "buy",
    native_identity: "purchase",
    kind: "BUY" as const,
    quantity_delta: "1",
    native_trade_amount_kopecks: clean.buys.value,
    native_total_basis: "includes_paid_nkd",
  };
  const redemption = {
    ...sale,
    event_key: "redemption",
    native_identity: null,
    kind: "REDEMPTION" as const,
    quantity_delta: "-1",
    native_trade_amount_kopecks: null,
    event_date: "2030-05-31",
    cash_legs: [
      {
        role: "redemption",
        date: "2030-05-31",
        account_cash_kopecks: "10000",
        instrument_flow_kopecks: "-10000",
        source_references: [],
        ownership: "repayment",
      },
    ],
  };
  detail.analysis.events.push(purchase, redemption);
  const open = async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(card)),
    );
    setup("/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A");
    const trigger = await screen.findByText("Проверить результат по счетам");
    fireEvent.click(trigger);
    return trigger.closest("details");
  };
  return { account, detail, clean, open, sale, purchase, redemption };
}

test("account check compares exact kopecks including opening value, one redemption and one XML/PDF credit", async () => {
  const { open } = bondCheckFixture();
  const check = await open();
  expect(check).toHaveTextContent("Итог и его составляющие за период сходятся до копейки");
  expect(check).toHaveTextContent("Не подтверждена история с первой покупки");
  expect(check).toHaveTextContent("1,25 ₽");
  expect(check).not.toHaveTextContent("В списке зачислений бумаги его нет");
});

test("the account check shows a refusal once per operation and withholds a positive result", async () => {
  const { detail, open } = bondCheckFixture();
  const coupon = detail.analysis.events[1];
  for (const key of ["one", "one", "two"])
    detail.analysis.events.push({
      ...coupon,
      event_key: key,
      kind: "UNRESOLVED",
      isin: null,
      effective_isin: null,
      current: false,
      counted: false,
      classification: "unknown",
      classification_origin: "user_choice",
      classification_status: "confirmed",
      reason_codes: ["payout_classification_conflict"],
      cash_legs: [{ ...coupon.cash_legs[0], role: "unknown", ownership: key }],
    });
  const check = await open();
  expect(check).toHaveTextContent("Возможная выплата по счёту 16.05.2030 · 1,25 ₽");
  expect(screen.getAllByText(/выбрано «Не принимать»/)).toHaveLength(1);
  expect(check).toHaveTextContent("Таких операций — 2.");
  expect(check).not.toHaveTextContent(/сходятся|В списке зачислений бумаги его нет/);
});

test("balanced arithmetic does not hide a missing purchase and redemption", async () => {
  const { detail, open } = bondCheckFixture();
  detail.analysis.events.splice(2);
  const check = await open();
  expect(check).toHaveTextContent("В расчёте есть покупки (100,01 ₽)");
  expect(check).toHaveTextContent("В расчёте есть погашение (100 ₽)");
  expect(check).not.toHaveTextContent(/сходятся|Расхождение в расчёте/);
});

test.each(["scope", "isin", "date", "current", "amount"] as const)(
  "a sale outside the account checks cannot cover a sale in the result (%s)",
  async (field) => {
    const { sale, detail, open } = bondCheckFixture();
    if (field === "scope") sale.native_source_account = "SYNTH-B";
    if (field === "isin") sale.isin = "RU000A000003";
    if (field === "date") sale.cash_settlement_date = detail.period.start;
    if (field === "current") sale.current = false;
    if (field === "amount") sale.native_trade_amount_kopecks = null;
    const check = await open();
    expect(check).toHaveTextContent("В расчёте есть продажи");
    expect(check).not.toHaveTextContent("сходятся");
  },
);

test("settlement can be proved by linked principal despite a missing commission", async () => {
  const { sale, redemption, detail, open } = bondCheckFixture();
  sale.counted = false;
  sale.commission_kopecks = null;
  sale.reason_codes = ["trade_components_missing"];
  sale.cash_settlement_date = detail.period.start;
  sale.cash_legs = [
    {
      ...redemption.cash_legs[0],
      role: "principal",
      ownership: "principal",
      account_cash_kopecks: "9007199254740992",
      instrument_flow_kopecks: "-9007199254740992",
    },
  ];
  redemption.cash_legs.push({ ...redemption.cash_legs[0], date: detail.period.start });
  expect(await open()).toHaveTextContent("сходятся до копейки");
});

test("a shared non-redemption credit does not hide a separate redemption mismatch", async () => {
  const { redemption, detail, open } = bondCheckFixture();
  redemption.cash_legs[0].account_cash_kopecks = "9999";
  const coupon = detail.analysis.events.find((row) => row.kind === "COUPON");
  if (!coupon) throw new Error("missing coupon");
  detail.analysis.events.push({
    ...coupon,
    event_key: "dividend",
    kind: "DIVIDEND",
    cash_legs: [{ ...coupon.cash_legs[0], role: "dividend" }],
  });
  const check = await open();
  expect(check).toHaveTextContent("однозначно связать");
  expect(check).toHaveTextContent("Погашение по зачислениям (99,99 ₽)");
  expect(check).not.toHaveTextContent("сходятся");
});

test("a later coupon sharing the redemption credit blocks amount comparison", async () => {
  const { redemption, detail, open } = bondCheckFixture();
  redemption.cash_legs[0].account_cash_kopecks = "9999";
  detail.analysis.events.push({
    ...redemption,
    event_key: "later-coupon",
    kind: "COUPON",
    cash_legs: [{ ...redemption.cash_legs[0], role: "coupon" }],
  });
  const check = await open();
  expect(check).toHaveTextContent("однозначно связать");
  expect(check).not.toHaveTextContent("Погашение по зачислениям");
  expect(check).not.toHaveTextContent("сходятся");
});

test.each(["key", "identity", "ownership"] as const)(
  "repeated %s cannot give a positive check",
  async (field) => {
    const { sale, detail, redemption, open } = bondCheckFixture();
    redemption.cash_legs[0].account_cash_kopecks = "9999";
    if (field === "ownership") redemption.cash_legs[0].ownership = "synthetic";
    else
      detail.analysis.events.push({
        ...sale,
        event_key: field === "key" ? sale.event_key : "another",
      });
    const check = await open();
    expect(check).toHaveTextContent(/повторяется|однозначно связать/);
    if (field !== "ownership")
      expect(check).toHaveTextContent("Погашение по зачислениям (99,99 ₽)");
    else expect(check).not.toHaveTextContent("Погашение по зачислениям");
    expect(check).not.toHaveTextContent("сходятся");
  },
);

test.each(["date", "scope", "isin", "uncounted"] as const)(
  "an unrelated or unconfirmed redemption cannot back the amount (%s)",
  async (field) => {
    const { redemption, detail, open } = bondCheckFixture();
    if (field === "date") redemption.cash_legs[0].date = detail.period.start;
    if (field === "scope") redemption.native_source_account = "SYNTH-B";
    if (field === "isin") redemption.isin = "RU000A000003";
    if (field === "uncounted") redemption.counted = false;
    const check = await open();
    expect(check).toHaveTextContent(
      /В расчёте есть погашение|Не подтверждено погашение|Не подтверждена привязка/,
    );
    expect(check).not.toHaveTextContent("сходятся");
  },
);

test.each(["supported", "partial"] as const)(
  "redemption legs are compared only against a comparable amount (%s)",
  async (status) => {
    const { redemption, clean, open } = bondCheckFixture();
    clean.redemption.status = status;
    const [leg] = redemption.cash_legs;
    leg.account_cash_kopecks = "4999";
    redemption.cash_legs.push({ ...leg, ownership: "second", account_cash_kopecks: "5000" });
    const check = await open();
    if (status === "supported")
      expect(check).toHaveTextContent(
        "Погашение по зачислениям (99,99 ₽) расходится с расчётом (100 ₽)",
      );
    else expect(check).not.toHaveTextContent("Погашение по зачислениям");
    expect(check).not.toHaveTextContent("сходятся");
  },
);

test("an unchanged payout total cannot hide a coupon classified as a dividend", async () => {
  const { clean, open } = bondCheckFixture();
  clean.coupons.value = "0";
  clean.dividends.value = "125";
  const check = await open();
  expect(check).toHaveTextContent("Купоны по зачислениям (1,25 ₽) расходятся с расчётом (0 ₽)");
  expect(check).not.toHaveTextContent("сходятся до копейки");
});

test("unknown coupon and partial dividend amounts cannot be compared as zero", async () => {
  const { clean, open } = bondCheckFixture();
  clean.coupons.value = null;
  clean.coupons.status = "unavailable";
  clean.dividends.value = "125";
  clean.dividends.status = clean.payouts.status = "partial";
  const check = await open();
  expect(check).toHaveTextContent("Для сверки итога не хватает данных");
  expect(check).not.toHaveTextContent(/по зачислениям|сходятся до копейки/);
});

test("a comparable dividend discrepancy is visible even when the coupon is unknown", async () => {
  const { clean, detail, open } = bondCheckFixture();
  const credit = detail.credited_payouts?.[0];
  if (!credit) throw new Error("missing synthetic credit");
  detail.analysis.events[1].kind = credit.kind = "DIVIDEND";
  clean.coupons.value = clean.payouts.value = null;
  clean.dividends.value = "124";
  const check = await open();
  expect(check).toHaveTextContent(
    "Дивиденды по зачислениям (1,25 ₽) расходятся с расчётом (1,24 ₽)",
  );
  expect(check).not.toHaveTextContent("Купоны по зачислениям");
});

test.each([
  ["COUPON", "payout_classification_conflict"],
  ["DIVIDEND", "overlap_flow_choice_conflict"],
] as const)(
  "a disputed %s classification is shown once without assigning the kind or security",
  async (kind, reason) => {
    const { detail, open } = bondCheckFixture();
    const credit = detail.analysis.events[1];
    const event = {
      ...credit,
      kind,
      event_key: "disputed",
      classification: kind.toLowerCase(),
      classification_origin: "user_choice",
      classification_status: "confirmed",
      isin: kind === "COUPON" ? null : credit.isin,
      effective_isin: null,
      current: false,
      counted: false,
      reason_codes: [reason],
      cash_legs: [{ ...credit.cash_legs[0], ownership: "disputed" }],
    };
    detail.analysis.events.push(event, event);
    const check = await open();
    expect(
      screen.getAllByText(
        /Возможная выплата по счёту 16.05.2030 · 1,25 ₽. Вид операции не подтверждён/,
      ),
    ).toHaveLength(1);
    expect(check).not.toHaveTextContent(/в выписке есть|Таких операций|Не принимать|сходятся/);
  },
);

test("unknown and partial amounts never hide a one-kopeck mismatch or an unattributed credit", async () => {
  const { clean, detail, open } = bondCheckFixture();
  clean.opening_value.value = "9007199254740992";
  clean.pnl.value = clean.dividends.value = null;
  clean.payouts.status = "partial";
  detail.analysis.events.push({
    ...detail.analysis.events[1],
    event_key: "unknown",
    isin: null,
    effective_isin: null,
    counted: false,
    current: false,
  });
  const check = await open();
  expect(check).toHaveTextContent("Расхождение в расчёте — стоимость и сделки");
  expect(check).toHaveTextContent("Неизвестно");
  expect(check).toHaveTextContent("без привязки к бумаге в выписке есть купон 16.05.2030 · 1,25 ₽");
  expect(check).not.toHaveTextContent("сходятся до копейки");
});

test("a stale statement, quantity mismatch, wrong valuation date and NKD conflict remain visible", async () => {
  const { account, detail, clean, open } = bondCheckFixture();
  account.proof_status = "stale";
  account.valuation_date = "2030-05-30";
  detail.analysis.closing.quantity = "3";
  clean.buys.assumptions = ["source_nkd_conflict"];
  const check = await open();
  expect(check).toHaveTextContent("Подтверждение истории счёта устарело");
  expect(check).toHaveTextContent("Нет оценки на конец периода");
  expect(check).toHaveTextContent("Остаток на 31.05.2030 — 3 шт.");
  expect(check).toHaveTextContent("В карточке другое количество — 0");
  expect(check).toHaveTextContent("НКД в документах расходится");
  expect(check).not.toHaveTextContent("сходятся до копейки");
});

test("selected account uses the confirmed closing quantity when the raw endpoint is absent", async () => {
  const { clean, detail, open } = bondCheckFixture();
  clean.is_open = false;
  const { closing, coverage } = detail.analysis;
  closing.quantity = closing.economic_value_kopecks = closing.reported_value_kopecks = null;
  closing.reason_codes = ["missing_endpoint"];
  coverage.quantity = coverage.endpoints = { complete: false, reason_codes: closing.reason_codes };
  const check = await open();
  expect(screen.getByRole("heading", { name: "Позиция закрыта" })).toBeVisible();
  expect(screen.queryByText(/Не по всем счетам подтверждён остаток/)).toBeNull();
  expect(check).toHaveTextContent("Остаток на 31.05.2030 — 0 шт.");
  expect(check).not.toHaveTextContent(/Количество по операциям не сверено|Нет сопоставимой оценки/);
});

test("one kopeck in the economic opening value prevents a false match even when the arithmetic balances", async () => {
  const { detail, open } = bondCheckFixture();
  detail.analysis.opening.economic_value_kopecks = "9007199254740992";
  const check = await open();
  expect(check).toHaveTextContent("Стоимость на начало периода расходится с оценкой на 30.04.2030");
  expect(check).not.toHaveTextContent("сходятся до копейки");
});

test.each(["0", null])(
  "a proved zero balance needs no separate NKD valuation (reported %s)",
  async (reported) => {
    const { detail, open } = bondCheckFixture();
    const { closing, coverage } = detail.analysis;
    closing.quantity = "0.00";
    closing.reported_value_kopecks = reported;
    closing.economic_value_kopecks = null;
    closing.valuation_basis = "reported_unknown";
    closing.reason_codes = ["bond_valuation_basis_unknown"];
    if (reported === null) {
      closing.reason_codes.push("missing_endpoint");
      coverage.endpoints = { complete: false, reason_codes: ["missing_endpoint"] };
    }
    coverage.valuation = { complete: false, reason_codes: closing.reason_codes };
    const check = await open();
    expect(check).toHaveTextContent("сходятся до копейки");
    expect(check).not.toHaveTextContent(/как в оценке учтён НКД|Не подтверждена стоимость/);
  },
);

test.each(["value", "other reason", "unrelated coverage"] as const)(
  "zero quantity cannot hide a discrepancy (%s)",
  async (field) => {
    const { clean, detail, open } = bondCheckFixture();
    const { closing, coverage } = detail.analysis;
    closing.economic_value_kopecks = null;
    closing.reason_codes = ["bond_valuation_basis_unknown"];
    if (field === "value") clean.closing_value.value = "1";
    if (field === "other reason") closing.reason_codes.push("quantity_value_conflict");
    if (field === "unrelated coverage")
      coverage.valuation = { complete: false, reason_codes: ["face_value_assumed"] };
    const check = await open();
    expect(check).toHaveTextContent(
      field === "value"
        ? "расходится с нулевым остатком"
        : field === "other reason"
          ? "как в оценке учтён НКД"
          : "Не подтверждена стоимость",
    );
    expect(check).not.toHaveTextContent("сходятся");
  },
);

test("the analytical zero has no invented broker row and an uncertain NKD basis is disclosed", async () => {
  const { detail, open } = bondCheckFixture();
  detail.analysis.closing.reported_value_kopecks = null;
  detail.analysis.opening.economic_value_kopecks = null;
  detail.analysis.opening.reason_codes = ["bond_valuation_basis_unknown"];
  const check = await open();
  expect(check).toHaveTextContent("Остаток на 31.05.2030 — 0 шт.");
  expect(check).toHaveTextContent("не подтверждено, как в оценке учтён НКД");
  expect(check).not.toHaveTextContent("сходятся до копейки");
});

test.each(["amount", "kind", "date", "key"] as const)(
  "a mismatched payout leg %s prevents a false match",
  async (field) => {
    const { detail, open } = bondCheckFixture();
    const event = detail.analysis.events[1];
    if (field === "amount")
      event.net_payout_kopecks = event.cash_legs[0].account_cash_kopecks = "124";
    if (field === "kind") event.kind = "DIVIDEND";
    if (field === "date") event.cash_legs[0].date = "2030-05-15";
    if (field === "key") event.event_key = "other-credit";
    const check = await open();
    expect(check).toHaveTextContent(
      field === "key"
        ? "Не для каждого зачисления найдена исходная операция"
        : "не совпадает с операцией",
    );
    if (field === "amount") expect(check).toHaveTextContent("16.05.2030 (1,24 ₽)");
    expect(check).not.toHaveTextContent("сходятся до копейки");
  },
);

test("a disagreement between XML and PDF is explained by source", async () => {
  const { detail, open } = bondCheckFixture();
  detail.analysis.coverage.payouts = { complete: false, reason_codes: ["pdf_xml_payout_mismatch"] };
  const check = await open();
  expect(check).toHaveTextContent("Суммы выплат в XML и PDF расходятся.");
  expect(check).not.toHaveTextContent("сходятся до копейки");
});

test("missing NKD and mismatched credited amounts prevent an affirmative check", async () => {
  const { detail, open } = bondCheckFixture();
  detail.analysis.events[0].accrued_interest_kopecks = null;
  if (!detail.credited_payouts) throw new Error("missing synthetic credit");
  detail.credited_payouts[0].net_payout_kopecks = "124";
  const check = await open();
  expect(check).toHaveTextContent("Не во всех сделках указан НКД");
  expect(screen.getByText(/^Выплаты · 1 ·/)).toHaveTextContent("1,24 ₽");
  expect(check).toHaveTextContent(
    "Зачисления в списке (1,24 ₽) расходятся с выплатами в расчёте (1,25 ₽)",
  );
  expect(check).not.toHaveTextContent("сходятся до копейки");
});

test("unconfirmed payout aggregate keeps both statement rows without summing possible duplicates", async () => {
  const card = instrumentCardFixture();
  card.summary.payouts.value = null;
  for (const account of card.accounts) {
    if (!account.detail) throw new Error("missing detail");
    account.detail.credited_payouts = [
      {
        event_key: "coupon/0",
        kind: "COUPON",
        event_date: "2030-04-30",
        net_payout_kopecks: "125",
      },
    ];
  }
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const title = await screen.findByText(/^Выплаты ·/);
  expect(title).toHaveTextContent(/^Выплаты · 2$/);
  fireEvent.click(title);
  expect(screen.getByText(/Общая сумма выплат не подтверждена/)).toBeVisible();
  const table = within(screen.getByRole("table", { name: "Выплаты инструмента" }));
  expect(table.getAllByText("1,25 ₽")).toHaveLength(2);
});

test("single-account coupon without price evidence is labelled as a payout", async () => {
  const card = instrumentCardFixture();
  const clean = card.accounts[0].clean;
  if (!clean) throw new Error("missing clean");
  clean.valuation_and_trades.value = clean.pnl.value = null;
  clean.known_result.status = "partial";
  clean.coupons.value = clean.payouts.value = clean.known_result.value = "12000";
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A");
  const heading = await screen.findByRole("heading", { name: "Выплаты за доступные даты" });
  expect(heading.closest("section")).toHaveTextContent("+120 ₽");
  expect(heading.closest("section")).toHaveTextContent("Переоценка недоступна");
  expect(screen.queryByRole("heading", { name: "Результат за всю историю" })).toBeNull();
});

test("unknown and genuine zero payout are not confused", async () => {
  const card = instrumentCardFixture();
  const clean = card.accounts[0].clean;
  if (!clean) throw new Error("synthetic clean fixture missing");
  clean.payouts.value = "0";
  clean.valuation_and_trades.value = null;
  clean.valuation_and_trades.status = "unavailable";
  clean.pnl.value = null;
  clean.known_result.value = "12000";
  clean.known_result.status = "partial";
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
  );
  const region = within(await screen.findByRole("region", { name: "Разложение результата" }));
  expect(
    region.getByRole("heading", { name: "Полученные выплаты" }).closest("section"),
  ).toHaveTextContent("0 ₽");
  expect(
    region.getByRole("heading", { name: "Изменение цены" }).closest("section"),
  ).toHaveTextContent("—");
  expect(
    region.getByRole("heading", { name: "Результат за всю историю" }).closest("section"),
  ).toHaveTextContent("+120 ₽");
});

test("older v2 card without additive payouts field leaves it unknown", async () => {
  const card = instrumentCardFixture();
  const oldSummary: Partial<typeof card.summary> = card.summary;
  delete oldSummary.payouts;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const region = within(await screen.findByRole("region", { name: "Разложение результата" }));
  expect(
    region.getByRole("heading", { name: "Полученные выплаты" }).closest("section"),
  ).toHaveTextContent("—");
});

test.each([
  [null, "50", "partial", "+1 ₽"],
  ["0", "0", "supported", "0 ₽"],
] as const)(
  "selected account keeps its partial value or genuine zero",
  async (pnl, known, status, shown) => {
    const card = instrumentCardFixture();
    const clean = card.accounts[0].clean;
    if (!clean) throw new Error("synthetic clean fixture missing");
    clean.pnl.value = pnl;
    clean.pnl.status = pnl === null ? "unavailable" : "supported";
    clean.known_result.value = known;
    clean.known_result.status = status;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(card)),
    );
    setup(
      "/v2/returns/instrument/RU000A000002?detail_scope=source%3ASYNTH-A&detail_start=2030-04-30&detail_end=2030-05-31",
    );
    const heading = await screen.findByRole("heading", { name: "Результат за всю историю" });
    expect(heading.closest("section")).toHaveTextContent(shown);
  },
);

test.each([
  "detail_scope=source%3ASYNTH-A&detail_start=2030-04-01&detail_end=2030-04-30",
  "detail_scope=source%3AMISSING",
  "detail_scope=source%3ASYNTH-A&detail_scope=source%3ASYNTH-B",
  "detail_scope=source%3ASYNTH-A&detail_start=2030-04-30",
  "detail_scope=",
  "detail_scope=source%3ASYNTH-A&detail_start=&detail_end=",
])("a changed or ambiguous scope never substitutes another result: %s", async (selection) => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(instrumentCardFixture())),
  );
  setup(`/v2/returns/instrument/RU000A000002?${selection}`);
  expect(await screen.findByRole("alert")).toHaveTextContent("Счёт или период изменились");
  expect(screen.queryByRole("heading", { name: "Результат за всю историю" })).toBeNull();
});

test("background refresh keeps the card and signals that data is updating", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let finish: (value: Response) => void = () => {};
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(response(instrumentCardFixture()))
    .mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        }),
    );
  vi.stubGlobal("fetch", fetch);
  setup("/v2/returns/instrument/RU000A000002", client);
  await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
  void client.refetchQueries({ queryKey: ["returns", "instrument-card"] });
  expect(await screen.findByText("Обновляем данные…")).toBeVisible();
  expect(screen.getByRole("heading", { level: 1, name: "Учебная акция" })).toBeVisible();
  await act(async () => finish(response(instrumentCardFixture())));
  await waitFor(() => expect(screen.queryByText("Обновляем данные…")).toBeNull());
});

test("standalone entry fetches one card only, renders compact native trades and returns to filters", async () => {
  const card = instrumentCardFixture();
  for (const account of card.accounts) {
    const event = account.detail?.analysis.events[0];
    if (!event || !account.detail) throw new Error("synthetic fixture missing");
    event.native_identity = "synthetic-native-pair";
    event.quantity_delta = "-10.000000";
    account.detail.analysis.events.push({
      ...event,
      event_key: "cash-only-nkd",
      native_identity: null,
      quantity_delta: null,
      native_trade_amount_kopecks: null,
    });
  }
  card.summary.coupons.value = "0";
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      calls.push(path);
      return response(card);
    }),
  );
  setup(
    "/v2/returns/instrument/RU000A000002?back=%2Fv2%2Freturns%3Fq%3Dsynthetic%26account%3Dboth",
  );
  await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
  expect(calls).toEqual(["/api/returns/instrument-card?isin=RU000A000002"]);
  expect(screen.queryByRole("heading", { name: "Полученные купоны" })).toBeNull();
  expect(screen.queryByText("source:SYNTH-A")).toBeNull();
  const disclosure = screen.getByText(/^Сделки ·/).closest("details");
  expect(disclosure).not.toHaveAttribute("open");
  fireEvent.click(screen.getByText(/^Сделки ·/));
  if (!disclosure) throw new Error("Missing trades disclosure");
  const trades = within(disclosure);
  expect(trades.getAllByRole("row")).toHaveLength(3);
  expect(trades.getAllByText("10")).toHaveLength(2);
  expect(trades.queryByText("cash-only-nkd")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "К доходности" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/v2/returns?q=synthetic&account=both");
});

test("invalid identity performs no read and foreign Back is not accepted", () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  setup("/v2/returns/instrument/not-an-isin?back=https%3A%2F%2Fexample.test");
  expect(screen.getByRole("alert")).toHaveTextContent("Инструмент не выбран");
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Назад" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/v2/returns");
});

test("late card response cannot paint another instrument page", async () => {
  let finish: (value: Response) => void = () => {};
  let signal: AbortSignal | null | undefined;
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) =>
      path.includes("RU000A000002")
        ? new Promise<Response>((resolve) => {
            finish = resolve;
            signal = init?.signal;
          })
        : Promise.resolve(response(instrumentCardFixture("RU000A000003"))),
    ),
  );
  setup("/v2/returns/instrument/RU000A000002");
  fireEvent.click(screen.getByRole("button", { name: "Другой инструмент" }));
  await waitFor(() => expect(signal?.aborted).toBe(true));
  await screen.findByRole("heading", { level: 1, name: "Проданная облигация" });
  await act(async () => finish(response(instrumentCardFixture())));
  expect(screen.queryByRole("heading", { name: "Учебная акция" })).toBeNull();
});

test.each([
  ["excluded_snapshots_only", "исключённых из расчёта доходности"],
  ["no_history", "В выписках пока недостаточно данных"],
])(
  "a direct link explains %s and restores portfolio filters without another request",
  async (reason, text) => {
    const get = vi.fn(async () =>
      response({
        contract_version: "returns_instrument_gap_v1",
        isin: "RU000A000002",
        name: "Учебная бумага",
        reason,
      }),
    );
    vi.stubGlobal("fetch", get);
    const back = "/v2/capital?tab=assets&query=test#positions";
    setup(`/v2/returns/instrument/RU000A000002?back=${encodeURIComponent(back)}`);
    expect(await screen.findByRole("heading", { name: "Учебная бумага" })).toBeVisible();
    expect(screen.getByText(text, { exact: false })).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: "Повторить" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Разложение результата" })).toBeNull();
    expect(get).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "К портфелю" }));
    await screen.findByText("Вернулись к списку");
    expect(screen.getByTestId("location")).toHaveTextContent("/v2/capital?tab=assets&query=test");
  },
);

test("statement-only card keeps financial history and skips the unavailable reference lookup", async () => {
  const getReference = vi.fn(() => referenceCardFixture);
  const card = { ...instrumentCardFixture(), has_reference: false };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002", undefined, getReference);
  expect(await screen.findByRole("heading", { name: "Учебная акция" })).toBeVisible();
  expect(screen.getByRole("region", { name: "Позиции и результат по счетам" })).toBeVisible();
  expect(getReference).not.toHaveBeenCalled();
});

test("validation failure is not an excluded account or a network retry", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            error: { code: "unprocessable", message: "returns_selection_invalid" },
          }),
          { status: 422 },
        ),
    ),
  );
  setup("/v2/returns/instrument/RU000A000002");
  expect(await screen.findByRole("alert")).toHaveTextContent("с такими параметрами");
  expect(screen.queryByText(/исключённых из расчёта/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Повторить" })).toBeNull();
});

test("a generic 422 from a failed reader does not imply exclusion or invalid parameters", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            error: { code: "unprocessable", message: "returns_selection_unavailable" },
          }),
          { status: 422 },
        ),
    ),
  );
  setup("/v2/returns/instrument/RU000A000002");
  expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось получить результат");
  expect(screen.queryByRole("button", { name: "Повторить" })).toBeNull();
  expect(screen.queryByText(/исключённых из расчёта/)).toBeNull();
});

test.each(["wrong-version", "wrong-isin", "wrong-account", "wrong-analysis-period"])(
  "standalone rejects mismatched server context: %s",
  async (kind) => {
    const value = instrumentCardFixture();
    if (kind === "wrong-version") Object.assign(value, { contract_version: "future" });
    if (kind === "wrong-isin") value.isin = "RU000A000003";
    if (kind === "wrong-account" && value.accounts[0].detail)
      value.accounts[0].detail.scope = "source:WRONG";
    if (kind === "wrong-analysis-period" && value.accounts[0].detail)
      value.accounts[0].detail.analysis.opening.date = "1990-01-01";
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(value)),
    );
    setup("/v2/returns/instrument/RU000A000002");
    expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось загрузить инструмент");
    expect(screen.queryByRole("heading", { name: "По счетам" })).toBeNull();
  },
);

test("known clean result remains visible when the account proof is stale", async () => {
  const value = instrumentCardFixture();
  value.accounts[1].detail = null;
  value.accounts[1].proof_status = "stale";
  value.accounts[1].included = true;
  value.accounts[1].reason_codes = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(value)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
  const accounts = within(
    within(screen.getByRole("region", { name: "Позиции и результат по счетам" })).getByRole(
      "table",
    ),
  );
  expect(accounts.getByText("0", { exact: true })).toBeVisible();
  expect(accounts.getByText("+12 ₽")).toBeVisible();
  expect(accounts.getAllByText("—").length).toBeGreaterThan(0);
  expect(accounts.getByText("−4 ₽")).toBeVisible();
  expect(accounts.queryByRole("columnheader", { name: "Годовых" })).toBeNull();
  expect(accounts.getAllByText("—")).toHaveLength(3);
  expect(accounts.queryByText("Не все показатели доступны")).toBeNull();
});

test.each(["0", "-1", "3.5", "03", "9007199254740992", "3&capital_account=4"])(
  "invalid Capital context %s does not select or hide an account",
  async (id) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(instrumentCardFixture())),
    );
    setup(`/v2/returns/instrument/RU000A000002?capital_account=${id}`);
    await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
    expect(screen.getByText(/Связь с выбранным счётом капитала не подтверждена/)).toBeVisible();
    expect(document.querySelector('[data-capital-context="true"]')).toBeNull();
    expect(screen.getByRole("link", { name: "Учебный счёт А" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Учебный счёт Б" })).toBeVisible();
  },
);

test("Capital entry highlights exact identity but keeps both accounts and its Back filter", async () => {
  const fetch = vi.fn(async () => response(instrumentCardFixture()));
  vi.stubGlobal("fetch", fetch);
  setup("/v2/returns/instrument/RU000A000002?capital_account=3&back=%2Fv2%2Fcapital%3Fmonth%3D91");
  await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
  expect(document.querySelector('[data-capital-context="true"]')).toHaveTextContent(
    "Учебный счёт А",
  );
  expect(screen.getByRole("link", { name: "Учебный счёт Б" })).toBeVisible();
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "К портфелю" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/v2/capital?month=91");
});

test("included account with missing quantity does not turn a known zero into a sold position", async () => {
  const value = instrumentCardFixture();
  value.summary.quantity.value = "0";
  value.summary.quantity.reason_codes = [
    "known_instrument_accounts_only",
    "instrument_accounts_missing_or_excluded",
  ];
  const missing = value.accounts[1].detail;
  if (!missing) throw new Error("missing synthetic detail");
  missing.closing_quantity = missing.analysis.closing.quantity = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(value)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
  expect(screen.queryByRole("heading", { name: "Позиция закрыта" })).toBeNull();
  const quantity = within(screen.getByRole("region", { name: "Известное количество инструмента" }));
  expect(quantity.getByRole("heading", { name: "Количество" })).toBeVisible();
  expect(quantity.getByText("0")).toBeVisible();
  expect(screen.getAllByText(/Не по всем счетам подтверждён остаток/)).toHaveLength(1);
});

test("partial component account sets are labelled known constituents without implying an exact bridge", async () => {
  const value = instrumentCardFixture();
  const partial = value.accounts[1].detail;
  if (!partial) throw new Error("missing synthetic detail");
  partial.pnl.value = partial.analysis.pnl.value = null;
  partial.pnl.reason_codes = ["missing_endpoint"];
  partial.analysis.pnl.status = "unavailable";
  partial.analysis.components.coupons.value = "777";
  const clean = value.accounts[1].clean;
  if (!clean) throw new Error("missing clean fixture");
  clean.pnl.value = null;
  clean.pnl.status = "unavailable";
  clean.known_result.value = "777";
  clean.known_result.status = "partial";
  clean.coupons.value = "777";
  value.summary.pnl.value = "1200";
  value.summary.pnl.reason_codes = ["instrument_accounts_missing_or_excluded"];
  value.summary.coupons.value = "4277";
  value.summary.payouts.value = "4977";
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(value)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
  expect(screen.getByRole("heading", { name: "Из чего сложился результат" })).toBeVisible();
  expect(
    screen.getByText(
      "Комиссии и налоги не входят в расчёт. По облигациям берём суммы сделок и оценку с НКД, когда он известен. Купоны учитываем по зачислению.",
    ),
  ).toBeVisible();
  expect(
    screen.getByRole("heading", { name: "Полученные выплаты" }).closest("section"),
  ).toHaveTextContent("+49,77 ₽");
  expect(screen.getByText(/Купоны: \+42,77 ₽/)).toBeVisible();
  expect(screen.getAllByText("+12 ₽").length).toBeGreaterThan(0);
});

test("whole result keeps the note about unattributed account money", async () => {
  const value = instrumentCardFixture();
  value.summary.pnl.value = "1200";
  value.summary.pnl.reason_codes = [
    "clean_partial_result",
    "account_money_unattributed",
    "income_assumed",
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(value)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
  expect(
    screen.getByText(
      /На счёте есть операции без привязки к бумаге: результат по ней может быть неполным\./,
    ),
  ).toBeVisible();
  const classification = screen.getByText(
    "Классификация выплаты основана на правиле по умолчанию.",
  );
  expect(classification).not.toBeVisible();
  fireEvent.click(screen.getByLabelText("Подробнее: Оговорки результата"));
  expect(classification).toBeVisible();
});

test("standalone instrument explains paid income greater than its exact total", async () => {
  const card = instrumentCardFixture();
  card.accounts = [card.accounts[0]];
  const detail = card.accounts[0].detail;
  if (!detail) throw new Error("missing synthetic detail");
  for (const metric of [
    card.summary.pnl,
    card.summary.coupons,
    card.summary.dividends,
    card.summary.valuation_and_trades,
    card.summary.redemption,
    card.summary.costs,
    card.summary.taxes,
  ])
    Object.assign(metric, { value: "0", estimate: false, reason_codes: [] });
  card.summary.pnl.value = detail.pnl.value = "400";
  detail.pnl.estimate = false;
  card.summary.coupons.value = "1000";
  card.summary.dividends.value = "500";
  card.summary.payouts.value = "1500";
  card.summary.valuation_and_trades.value = "-1100";
  const clean = card.accounts[0].clean;
  if (!clean) throw new Error("missing clean fixture");
  clean.pnl.value = clean.known_result.value = "400";
  clean.coupons.value = "1000";
  clean.dividends.value = "500";
  const metric = (value: string) => ({
    value,
    status: "supported" as const,
    reason_codes: [],
    assumptions: [],
  });
  detail.analysis.pnl = metric("400");
  for (const key of Object.keys(detail.analysis.components))
    Object.assign(
      detail.analysis.components[key as keyof typeof detail.analysis.components],
      metric("0"),
    );
  Object.assign(detail.analysis.components, {
    valuation_and_trades: metric("-1100"),
    coupons: metric("1000"),
    dividends: metric("500"),
    payouts: metric("1500"),
    price_and_trades: metric("-800"),
    commissions: metric("100"),
    paid_nkd: metric("200"),
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const region = within(await screen.findByRole("region", { name: "Разложение результата" }));
  expect(region.getByText(/Купоны: \+10 ₽ · Дивиденды: \+5 ₽/)).toBeVisible();
  expect(
    region.getByRole("heading", { name: "Результат за всю историю" }).closest("section"),
  ).toHaveTextContent("+4 ₽");
  expect(region.queryByText(/^Комиссии:/)).toBeNull();
});

test.each([true, false])(
  "card explains missing summary values once, with reasons=%s",
  async (withReasons) => {
    const card = instrumentCardFixture();
    for (const key of ["valuation_and_trades", "payouts", "pnl"] as const) {
      card.summary[key] = {
        ...card.summary[key],
        value: null,
        reason_codes: withReasons ? ["missing_endpoint"] : [],
      };
    }
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(card)),
    );
    setup("/v2/returns/instrument/RU000A000002");
    const section = await screen.findByRole("region", { name: "Разложение результата" });
    const note = within(section).getByRole("note");
    expect(note).toBeVisible();
    expect(note).toHaveTextContent(
      withReasons
        ? "Не хватает стоимости на границе периода."
        : "Нет подтверждённого значения для этого периода.",
    );
    expect(note.textContent?.split(".").filter(Boolean)).toHaveLength(1);
    expect(within(section).getAllByText("—")).toHaveLength(3);
  },
);

test("bridge draws equality only when the shown parts add up to the total", async () => {
  // Fixture summary: −34 ₽ + 49,77 ₽ against a 12 ₽ total from another account set.
  const partial = instrumentCardFixture();
  partial.summary.payouts.value = "4977";
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(partial)),
  );
  const { unmount } = setup("/v2/returns/instrument/RU000A000002");
  const region = within(await screen.findByRole("region", { name: "Разложение результата" }));
  expect(region.queryByText("Итог")).toBeNull();
  expect(region.queryByText("=")).toBeNull();
  expect(
    region.getByText(
      "Части и итог посчитаны по разным наборам данных, поэтому их сумма не равна итогу.",
    ),
  ).toBeVisible();
  unmount();

  const whole = instrumentCardFixture();
  whole.summary.valuation_and_trades.value = "-3400";
  whole.summary.payouts.value = "4600";
  whole.summary.pnl.value = "1200";
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(whole)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const exact = within(await screen.findByRole("region", { name: "Разложение результата" }));
  expect(exact.getByText("Итог")).toBeVisible();
  expect(exact.getByText("=")).toBeInTheDocument();
  expect(exact.queryByText(/по разным наборам данных/)).toBeNull();
});

test("matching partial numbers never draw a complete equality", async () => {
  // Account A knows valuation and trades (100 ₽) but not payouts; account B knows
  // payouts (0 ₽) but not valuation. The available total is 100 ₽ and stays partial.
  const card = instrumentCardFixture();
  const partial = (value: string) => ({
    value,
    unit: "kopecks" as const,
    method: "known_clean_instruments",
    estimate: true,
    reason_codes: ["clean_partial_result"],
  });
  card.summary.valuation_and_trades = partial("10000");
  card.summary.payouts = partial("0");
  card.summary.pnl = partial("10000");
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const region = within(await screen.findByRole("region", { name: "Разложение результата" }));
  expect(region.queryByText("Итог")).toBeNull();
  expect(region.queryByText("=")).toBeNull();
  expect(region.queryByText("+")).toBeNull();
  expect(region.getByText("по доступным данным")).toBeVisible();
  expect(region.getAllByText(/Это не полный итог/)).toHaveLength(1);
  expect(region.queryByText(/по разным наборам данных/)).toBeNull();
});

test.each(["2030-05-31", "2030-02-10"])(
  "one account card shows annual XIRR and holding end %s",
  async (holdingEnd) => {
    const card = instrumentCardFixture();
    const rate = (method: "simple_return" | "xirr", value: string | null) => ({
      value,
      status: "supported" as const,
      reason_codes: value === null ? ["short_holding"] : [],
      assumptions: [],
      method,
      annualized: method === "xirr",
      invested_kopecks: "100000",
      start_date: "2029-01-10",
      end_date: "2030-05-31",
      holding_end_date: holdingEnd,
      holding_days: 506,
      weighted_holding_days: "506.00",
    });
    const clean = card.accounts[0].clean;
    if (!clean) throw new Error("fixture needs a clean account");
    card.accounts = [
      {
        ...card.accounts[0],
        clean: {
          ...clean,
          modified_dietz: { ...clean.modified_dietz, value: "15.72" },
          simple_return: rate("simple_return", "0.1004"),
          xirr: rate("xirr", "0.1212"),
        },
      },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(card)),
    );
    setup("/v2/returns/instrument/RU000A000002");
    await screen.findByRole("heading", { level: 1, name: "Учебная акция" });
    const result = screen
      .getByRole("heading", { name: "Результат за всю историю" })
      .closest("section");
    expect(result).toHaveTextContent("+10,0%");
    expect(result).toHaveTextContent("на вложенное · +12,1% годовых");
    expect(result).toHaveTextContent(
      holdingEnd === "2030-02-10"
        ? "Владение: 10.01.2029 — 10.02.2030 · выплаты учтены по 31.05.2030"
        : "Владение: 10.01.2029 — 31.05.2030",
    );
    expect(screen.queryByText(/Modified Dietz/)).toBeNull();
    expect(screen.queryByText(/1\s?572/)).toBeNull();
    expect(screen.getByText("Проверить результат по счетам")).toBeInTheDocument();
  },
);

test("purchases start at five per account, follow account rates and retain exact kopecks in titles", async () => {
  const card = instrumentCardFixture();
  card.accounts[0].purchases = Array.from({ length: 12 }, (_, index) => ({
    id: `synthetic-${index}`,
    date: "2030-05-01",
    settlement_date: "2030-05-02",
    quantity: "1",
    remaining_quantity: "0",
    cost_kopecks: "10049",
    sale_proceeds_kopecks: "11099",
    value_kopecks: "0",
    price_result_kopecks: "1050",
    return_fraction: "0.10449",
    status: "supported" as const,
    reason_codes: [],
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(card)),
  );
  setup("/v2/returns/instrument/RU000A000002");
  const purchases = await screen.findByRole("region", { name: "Результат сохранённых покупок" });
  const accounts = screen.getByRole("region", { name: "Позиции и результат по счетам" });
  expect(
    accounts.compareDocumentPosition(purchases) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  const table = within(purchases).getByRole("table");
  expect(within(table).getAllByRole("row")).toHaveLength(6);
  expect(within(table).getAllByText("+11 ₽")).toHaveLength(5);
  expect(within(table).getAllByText("+10,4%")).toHaveLength(5);
  expect(
    [...table.querySelectorAll("td[title]")].some(
      (cell) => cell.getAttribute("title") === "10,50\u00a0₽",
    ),
  ).toBe(true);
  fireEvent.click(within(purchases).getByRole("button", { name: "Показать все 12" }));
  expect(within(table).getAllByRole("row")).toHaveLength(13);
  fireEvent.click(within(purchases).getByRole("button", { name: "Свернуть покупки" }));
  expect(within(table).getAllByRole("row")).toHaveLength(6);
});

test("an invalidated card hides the previous success until the authoritative refresh succeeds", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let finish: (value: Response) => void = () => {};
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(response(instrumentCardFixture()))
      .mockImplementationOnce(
        () =>
          new Promise<Response>((resolve) => {
            finish = resolve;
          }),
      ),
  );
  setup("/v2/returns/instrument/RU000A000002", client);
  await screen.findByRole("heading", { name: "Результат за всю историю" });
  void client.invalidateQueries({ queryKey: ["returns", "instrument-card"] });
  await screen.findByRole("status", { name: "Загружаем инструмент…" });
  expect(screen.queryByRole("heading", { name: "Результат за всю историю" })).toBeNull();
  expect(screen.getByRole("button", { name: "К доходности" })).toBeVisible();
  await act(async () => finish(response(instrumentCardFixture())));
  await screen.findByRole("heading", { name: "Результат за всю историю" });
});

// Exercise the real transport and shell. An API mock alone skips write notification.
const referenceIsin = "RU000A000002";
const referenceRoute = `/v2/returns/instrument/${referenceIsin}`;
const instrumentEndpoint = `/api/returns/instrument-card?isin=${referenceIsin}`;
const bondEndpoint = "/api/owner-reference/bonds";
function bondCoverage(name: string) {
  return {
    as_of: "2030-05-31",
    records: [
      {
        name,
        isin: referenceIsin,
        status: "missing",
        missing: ["group"],
        current: {},
        known_at_snapshot: { values: {} },
        subsequent_observations: { values: {} },
        provider: {},
        provider_ratings: [],
        history: [],
        positions: [
          {
            holding: 1,
            account_name: "Учебный счёт",
            basis: { reason_codes: [] },
            price_signal: { reason_codes: ["previous_snapshot_missing"] },
            yields: [
              { type: "maturity", percent: null, reason_codes: ["full_unit_price_missing"] },
              { type: "offer", percent: null, reason_codes: ["offer_not_applicable"] },
            ],
          },
        ],
      },
    ],
  };
}

test.each(["scroll", "open"])(
  "loads the bond reference on %s without blocking the card",
  async (action) => {
    let notify = () => {};
    const observe = vi.fn();
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
          notify = () => callback([{ isIntersecting: true }]);
        }
        observe = observe;
        disconnect = vi.fn();
      },
    );
    let reads = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (path: string) => {
        if (path === instrumentEndpoint)
          return response({ ...instrumentCardFixture(), kind: "bond" });
        if (path === `${bondEndpoint}?isin=${referenceIsin}`) {
          reads++;
          return response(bondCoverage("Облигация"));
        }
        throw new Error(path);
      }),
    );
    setup(referenceRoute);
    const summary = await screen.findByText("Карточка облигации");
    await waitFor(() => expect(observe).toHaveBeenCalled());
    expect(reads).toBe(0);
    if (action === "open") fireEvent.click(summary);
    else await act(async () => notify());
    expect(await screen.findByText(/^Карточка облигации ·/)).toBeVisible();
    expect(reads).toBe(1);
  },
);

test("hides an invalidated bond date while the replacement read is pending", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const queryKey = ["bond-reference", undefined, referenceIsin, ""];
  client.setQueryData(queryKey, { ...bondCoverage("Архив"), as_of: "2028-01-31" });
  await client.invalidateQueries({ queryKey, refetchType: "none" });
  let finish!: (value: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      if (path === instrumentEndpoint)
        return response({ ...instrumentCardFixture(), kind: "bond" });
      if (path === `${bondEndpoint}?isin=${referenceIsin}`) return pending;
      throw new Error(path);
    }),
  );
  setup(referenceRoute, client);
  fireEvent.click(await screen.findByText("Карточка облигации"));
  expect(screen.queryByText(/31.01.2028/)).toBeNull();
  expect(await screen.findByText("Загружаю облигации…")).toBeVisible();
  const threshold = screen.getByLabelText(/Досрочно проверить рейтинг/);
  expect(threshold).toBeDisabled();
  await act(async () => finish(response(bondCoverage("Обновлена"))));
  expect(await screen.findByText(/^Карточка облигации ·/)).toBeVisible();
  expect(threshold).toBeEnabled();
});

test.each(["confirmed", "lost response", "server failure"])(
  "keeps the instrument and bond form on apply with %s",
  async (outcome) => {
    let readCard = 0;
    let readBond = 0;
    let applied = 0;
    let finish: (value: Response) => void = () => {};
    const nextCard = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const card = { ...instrumentCardFixture(), kind: "bond", name: "До записи" };
    const preview = {
      token: "test-confirmation",
      write_count: 1,
      instruments: [{ isin: referenceIsin, changes: [] }],
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (path: string) => {
        if (path === instrumentEndpoint) return ++readCard === 1 ? response(card) : nextCard;
        if (path === `${bondEndpoint}?isin=${referenceIsin}`)
          return response(bondCoverage(++readBond === 1 ? "До записи" : "Справочник перечитан"));
        if (path === `${bondEndpoint}/preview`) return response(preview);
        if (path === `${bondEndpoint}/apply`) {
          applied++;
          if (outcome === "lost response") throw new TypeError("lost ACK");
          return outcome === "server failure"
            ? new Response("{}", { status: 502 })
            : response(preview);
        }
        throw new Error(path);
      }),
    );
    setup(referenceRoute);
    fireEvent.click(await screen.findByText(/^Карточка облигации ·/));
    fireEvent.click(screen.getByText("Добавить или уточнить данные"));
    const field = screen.getByLabelText("Изменения по ISIN");
    const input = JSON.stringify({ instruments: [{ isin: referenceIsin }] });
    fireEvent.change(field, { target: { value: input } });
    fireEvent.click(screen.getByRole("button", { name: "Проверить изменения" }));
    const apply = await screen.findByRole("button", { name: /Подтвердить изменения/ });
    expect(readCard).toBe(1);
    expect(readBond).toBe(1);
    fireEvent.click(apply);
    await screen.findByRole("status", { name: "Загружаем инструмент…" });
    expect(screen.queryByRole("heading", { name: "До записи" })).toBeNull();
    await act(async () => finish(response({ ...card, name: "Перечитанная карточка" })));
    await screen.findByRole("heading", { level: 1, name: "Перечитанная карточка" });
    expect(
      await screen.findByRole("region", { name: "Карточка · Справочник перечитан" }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Обновить" })).toBeVisible();
    expect(field).toBeVisible();
    expect(field).toHaveValue(outcome === "confirmed" ? "" : input);
    expect(screen.queryByRole("button", { name: /Подтвердить изменения/ })).toBeNull();
    expect(
      await screen.findByText(
        outcome === "confirmed" ? /Сохранено полей · 1/ : /Не удалось подтвердить сохранение/,
      ),
    ).toBeVisible();
    expect([readCard, readBond, applied]).toEqual([2, 2, 1]);
  },
);

test.each(["refresh", "mapping"])(
  "restores the current instrument and rereads its bond after provider %s",
  async (action) => {
    let readCard = 0;
    let readBond = 0;
    let readProvider = 0;
    const mapped = {
      ...referenceCardFixture,
      mapping: { ...referenceCardFixture.mapping, state: "mapped" as const },
    };
    const provider = `/api/instruments/reference/by-isin/${referenceIsin}`;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (path: string) => {
        if (path === instrumentEndpoint)
          return response({
            ...instrumentCardFixture(),
            kind: "bond",
            name: `Инструмент ${++readCard}`,
          });
        if (path === `${bondEndpoint}?isin=${referenceIsin}`)
          return response(bondCoverage(`Выпуск ${++readBond}`));
        if (path === `${provider}/discover`)
          return response({
            candidates: [{ provider_instrument_id: "candidate", name: "Кандидат" }],
          });
        if (path === `${provider}/${action}`) return response(mapped);
        throw new Error(path);
      }),
    );
    setup(referenceRoute, undefined, () => {
      if (++readProvider === 1) return action === "refresh" ? mapped : referenceCardFixture;
      return { ...mapped, data: { provider_name: "Новое название из сохранённых сведений" } };
    });
    fireEvent.click(await screen.findByText(/^Карточка облигации ·/));
    await screen.findByRole("region", { name: "Карточка · Выпуск 1" });
    if (action === "mapping") {
      fireEvent.click(await screen.findByRole("button", { name: "Найти точную привязку" }));
      const confirm = await screen.findByRole("button", { name: "Подтвердить" });
      expect([readCard, readBond, readProvider]).toEqual([1, 1, 1]);
      fireEvent.click(confirm);
    } else {
      fireEvent.click(await screen.findByRole("button", { name: "Обновить сведения" }));
    }
    expect(await screen.findByRole("heading", { level: 1, name: "Инструмент 2" })).toBeVisible();
    expect(await screen.findByRole("region", { name: "Карточка · Выпуск 2" })).toBeVisible();
    expect(await screen.findByText("Новое название из сохранённых сведений")).toBeVisible();
    expect([readCard, readBond, readProvider]).toEqual([2, 2, 2]);
  },
);
