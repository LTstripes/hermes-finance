import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  MemoryRouter,
  Router,
  UNSAFE_createBrowserHistory as createBrowserHistory,
  useLocation,
} from "react-router";
import { it, afterEach, beforeEach, vi, expect } from "vitest";
import {
  investmentResultsQuery,
  type InvestmentMonths,
  type InvestmentAssetClass,
  type InvestmentWindow,
} from "../../api/investmentResults";
import {
  investmentResultsFixture,
  mixedResults,
  mixedWithArchive,
  pagedResults,
} from "../../test/investmentResultsFixture";
import { availableReserve } from "../availableReserve";
import { rememberInstrumentScroll } from "../instrumentScroll";
import { m } from "../returns/fixtures";
import { holdingsQuery, type InvestmentHoldings } from "../returns/holdings";
import { UiV2ReturnsEntry } from "../UiV2Entry";
import { StatementCalendar } from "./StatementCalendar";
import { matchingRates } from "./ResultFigures";
import { resultTableLink, selectResults } from "./resultTable";

vi.unmock("../UiV2MonthPlate");

const reserve = {
  purpose: "liquid_reserve",
  access: "immediate",
  balance_kopecks: "9007199254740993",
  free_after_obligation_kopecks: null,
};
const as_of = "2031-11-28";
it("keeps the same immediate reserve as Income, with precise amounts and uncovered commitments", () => {
  const savings = {
    as_of,
    records: [
      reserve,
      { ...reserve, purpose: "obligation", free_after_obligation_kopecks: 8 },
      { ...reserve, purpose: "obligation" },
      { ...reserve, access: "term" },
      { ...reserve, purpose: "target" },
    ],
  };
  const result = availableReserve(savings);
  expect(result.known).toBe(9007199254741001n);
  expect(result.items).toHaveLength(2);
  expect(result.partial).toBe(true);
  expect(
    availableReserve({ as_of, records: [{ ...reserve, purpose: "unknown" }] }).known,
  ).toBeNull();
  expect(availableReserve({ as_of, records: [{ ...reserve, balance_kopecks: 0 }] }).known).toBe(0n);
  expect(availableReserve({ as_of, records: [] }).known).toBeNull();
});

function response(window: InvestmentWindow) {
  const positions = window.positions ?? [];
  return {
    period: window.period,
    performance: {
      period: window.period,
      estimate: false,
      pnl_kopecks: null,
      xirr: { value: "13.527", reason: null },
      twrr: { value: null, reason: "class_flows" },
    },
    scopes: positions.map((p) => ({ id: p.scope, account_id: p.account_id })),
    classes: (window.classes ?? []).map((group) => ({
      id: group.id as InvestmentAssetClass,
      items: positions
        .filter((p) => p.asset_class === group.id)
        .map(({ scope, isin }) => ({ scope, isin })),
    })),
  };
}
it("requires class, scope, account, identity and interval to agree before displaying annualized return", () => {
  const window = investmentResultsFixture({
    reportingMonthId: 11,
    months: [1],
    scopes: ["account:2"],
    assetClasses: ["stock"],
  }).windows[0];
  const ok = response(window);
  const matches = (data: typeof ok) => matchingRates(data, window, "account:2", "stock");
  expect(matches(ok)).toBe(ok.performance);
  expect(matches({ ...ok, period: { ...ok.period, end: "2031-10-31" } })).toBeNull();
  expect(matches({ ...ok, scopes: [{ id: "account:2", account_id: 1 }] })).toBeNull();
  expect(matches({ ...ok, classes: [{ ...ok.classes[0], id: "bond" }] })).toBeNull();
  expect(
    matches({
      ...ok,
      classes: [
        { ...ok.classes[0], items: [{ scope: "account:1", isin: ok.classes[0].items[0].isin }] },
      ],
    }),
  ).toBeNull();
  expect(
    matches({
      ...ok,
      classes: [{ ...ok.classes[0], items: [{ scope: "account:2", isin: "RU000SYN0001" }] }],
    }),
  ).toBeNull();
  expect(matchingRates(ok, window, "account:1", "stock")).toBeNull();
});
function Probe() {
  return <output data-testid="location">{useLocation().search}</output>;
}
beforeEach(() => {
  if (!HTMLDialogElement.prototype.showModal) {
    HTMLDialogElement.prototype.showModal = function () {
      this.open = true;
    };
    HTMLDialogElement.prototype.close = function () {
      this.open = false;
    };
  }
  vi.stubGlobal("scrollTo", vi.fn());
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});
function setupApi(
  modify?: (w: InvestmentWindow) => void,
  monthly?: (data: unknown[]) => Promise<Response>,
  catalogue?: () => Promise<Response>,
) {
  const reads: string[] = [];
  const reports = [12, 11, 10].map((id) => ({
    id,
    year: 2031,
    month: id,
    snapshot_date: `2031-${id}-28`,
    status: id === 12 ? "draft" : "closed",
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { pathname, searchParams: p, search } = new URL(String(input), "http://localhost");
      reads.push(`${init?.method ?? "GET"} ${pathname}${search}`);
      let data: unknown;
      if (pathname === "/api/months") data = reports;
      else if (pathname === "/api/months/working-status")
        data = { month: reports[0], completed_steps: 4, total_steps: 9 };
      else if (pathname === "/api/instruments" && catalogue) return catalogue();
      else if (pathname === "/api/returns/investment-results/holdings")
        data = { contract_version: "investment_holdings_v1", instruments: [] };
      else if (pathname === "/api/returns/investment-results/monthly") {
        const values = p.getAll("reporting_month_id").map((id) => {
          const result = investmentResultsFixture({
            reportingMonthId: Number(id),
            view: "summary",
            months: [1],
            scopes: p.getAll("scope"),
            assetClasses: p.getAll("asset_class") as InvestmentAssetClass[],
          });
          modify?.(result.windows[0]);
          return result;
        });
        if (p.has("detail_month_id")) {
          // Exercise independent recovery when the combined request fails.
          if (monthly) return new Response(null, { status: 503 });
          const detail = investmentResultsFixture({
            reportingMonthId: Number(p.get("detail_month_id")),
          });
          for (const w of detail.windows) modify?.(w);
          return Response.json({ monthly: values, detail });
        }
        if (monthly) return monthly(values);
        data = p.has("include_holdings")
          ? {
              monthly: values,
              holdings: { contract_version: "investment_holdings_v1", instruments: [] },
            }
          : values;
      } else if (
        pathname === "/api/returns/investment-results" ||
        pathname === "/api/returns/asset-result"
      ) {
        const fixture = investmentResultsFixture({
          reportingMonthId: Number(p.get("reporting_month_id") || 11),
          view: p.get("view") === "summary" ? "summary" : "detail",
          months: p.has("months") ? (p.getAll("months").map(Number) as InvestmentMonths[]) : [1],
          scopes: p.getAll("scope"),
          assetClasses: p.getAll("asset_class") as InvestmentAssetClass[],
        });
        for (const w of fixture.windows) modify?.(w);
        data = pathname.endsWith("asset-result") ? response(fixture.windows[0]) : fixture;
      } else data = [];
      return new Response(JSON.stringify(data), {
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 10000 } },
  });
  return { client, reads, reports };
}
function setup(path = "/v2/returns", ...options: Parameters<typeof setupApi>) {
  const { client, reads } = setupApi(...options);
  mountResults(path, client);
  return reads;
}
function mountResults(path: string, client: QueryClient) {
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Probe />
        <UiV2ReturnsEntry />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

it("uses the latest closed month for the sidebar even on a historical report", async () => {
  const { client, reads, reports } = setupApi();
  reports.shift();
  mountResults("/v2/returns?view=results&month=10", client);
  // This is the first mount of the lazy Returns bundle in this file.
  await screen.findByRole("link", { name: /Рабочий месяц: .*28\.11\.2031/ }, { timeout: 4000 });
  expect(reads).not.toContain("GET /api/months/working-status");
});

it("requests live step counts when there is a newer draft", async () => {
  const reads = setup();
  await screen.findByRole("link", { name: /Рабочий месяц: .*4 из 9 шагов/ });
  expect(reads).toContain("GET /api/months/working-status");
});

it("loads chart and holding rates together after Composition, with no extra detail or overview", async () => {
  const { client, reads } = setupApi();
  client.setQueryData(
    investmentResultsQuery({ reportingMonthId: 11 }).queryKey,
    investmentResultsFixture(),
  );
  mountResults("/v2/returns?view=results", client);
  await screen.findByRole("group", { name: "Результат по месяцам" });
  expect(client.getQueryData(holdingsQuery.queryKey)).toEqual({
    contract_version: "investment_holdings_v1",
    instruments: [],
  });
  expect(reads.filter((url) => url.includes("investment-results"))).toEqual([
    "GET /api/returns/investment-results/monthly?reporting_month_id=10&include_holdings=true",
  ]);
  expect(reads.some((url) => url.includes("/returns/overall"))).toBe(false);
});

it("starts the monthly chart without waiting for the period and defers unverified rates", async () => {
  const { client, reads } = setupApi();
  const fetchApi = globalThis.fetch;
  const hold = deferred();
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).includes("investment-results?")) await hold.promise;
    return fetchApi(input, init);
  });
  mountResults("/v2/returns?view=results&months=3", client);
  await vi.waitFor(() => expect(reads.some((path) => path.includes("/monthly?"))).toBe(true));
  expect(reads.some((path) => path.includes("asset-result?"))).toBe(false);
  expect(screen.queryByRole("group", { name: "Результат по месяцам" })).toBeNull();
  await act(async () => hold.resolve());
  await screen.findByRole("group", { name: "Результат по месяцам" });
  expect(reads.filter((path) => path.includes("/monthly?"))).toHaveLength(1);
  expect(reads.some((path) => path.includes("/returns/overall"))).toBe(false);
});

it.each([
  ["/v2/returns", 1],
  ["/v2/returns?view=results&months=3", 2],
] as const)("cancels pending result requests on the calendar from %s", async (path, count) => {
  const { client, reads } = setupApi();
  const fetchApi = globalThis.fetch;
  const signals: AbortSignal[] = [];
  const hold = deferred();
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).includes("investment-results") && init?.signal) {
      signals.push(init.signal);
      await hold.promise;
    }
    return fetchApi(input, init);
  });
  mountResults(path, client);
  await vi.waitFor(() => expect(signals).toHaveLength(count));
  await userEvent.click(await screen.findByRole("link", { name: /Год по выпискам/ }));
  await vi.waitFor(() => expect(reads.some((r) => r.includes("statement-periods?"))).toBe(true));
  expect(signals.every((s) => s.aborted)).toBe(true);
  expect(reads.some((r) => r.includes("returns/overall"))).toBe(false);
  await act(async () => hold.resolve());
});

it("keeps totals readable without drawing zeros or gaps until the chart succeeds", async () => {
  const hold = deferred();
  let fail = true;
  const reads = setup(
    undefined,
    (w) => {
      if (w.months === 1) w.totals.result.known_kopecks = "0";
    },
    async (values) => {
      await hold.promise;
      return fail ? new Response(null, { status: 503 }) : Response.json(values);
    },
  );
  expect(
    await screen.findByText("Загружаем результат по месяцам…", {}, { timeout: 4000 }),
  ).toBeVisible();
  expect(screen.getByRole("table", { name: "Результат по инструментам" })).toBeVisible();
  const chart = () => screen.queryByRole("group", { name: "Результат по месяцам" });
  expect(chart()).toBeNull();
  expect(screen.queryByText(/Прочерк/)).toBeNull();
  hold.resolve();
  const error = await screen.findByRole("alert");
  expect(error).toHaveTextContent("Не удалось загрузить результат по месяцам");
  expect(chart()).toBeNull();
  fail = false;
  fireEvent.click(within(error).getByRole("button", { name: "Повторить" }));
  const ready = await screen.findByRole("group", { name: "Результат по месяцам" });
  expect(within(ready).getByRole("button", { name: /Ноябрь.*0\s*₽/i })).toBeInTheDocument();
  expect(screen.getByText(/Прочерк/)).toBeVisible();
  expect(reads.filter((r) => r.includes("/monthly?"))).toEqual([
    "GET /api/returns/investment-results/monthly?reporting_month_id=10&detail_month_id=11",
    ...Array(2).fill("GET /api/returns/investment-results/monthly?reporting_month_id=10"),
  ]);
  expect(reads.filter((r) => r.includes("view=detail"))).toHaveLength(1);
});

it("shows confirmed gaps without a zero axis when all selected monthly amounts are unavailable", async () => {
  setup(undefined, (w) => {
    if (w.months === 1) {
      w.totals.result.known_kopecks = null;
      w.totals.result.coverage = "unavailable";
    }
  });
  const chart = await screen.findByRole("group", { name: "Результат по месяцам" });
  expect(within(chart).getByRole("button", { name: /Ноябрь.*Нет данных/i })).toBeInTheDocument();
  expect(
    within(chart).getByRole("button", { name: /Январь.*Нет закрытого отчёта/i }),
  ).toBeInTheDocument();
  expect(chart).not.toHaveTextContent(/0\s*₽/);
});

it("keeps a new period when the original paired response arrives last", async () => {
  const { client, reads } = setupApi();
  const fetchApi = globalThis.fetch;
  const hold = deferred();
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const result = await fetchApi(input, init);
    if (String(input).includes("detail_month_id=")) await hold.promise;
    return result;
  });
  mountResults("/v2/returns?view=results", client);
  await vi.waitFor(() =>
    expect(reads.some((url) => url.includes("detail_month_id=11"))).toBe(true),
  );
  fireEvent.click(await screen.findByRole("button", { name: "3 мес." }));
  const name = "Результат по месяцам";
  await screen.findByRole("group", { name });
  await act(async () => hold.resolve());
  expect(within(screen.getByRole("group", { name })).getAllByRole("button")).toHaveLength(3);
  expect(screen.getByRole("button", { name: "3 мес." })).toHaveAttribute("aria-pressed", "true");
});
it("never inserts a late chart into another period", async () => {
  const hold = deferred();
  const reads = setup(undefined, undefined, async (values) => {
    if (values.length === 1) await hold.promise;
    return Response.json(values);
  });
  await screen.findByText("Загружаем результат по месяцам…");
  fireEvent.click(screen.getByRole("button", { name: "3 мес." }));
  const chart = await screen.findByRole("group", { name: "Результат по месяцам" });
  await act(async () => hold.resolve());
  expect(within(chart).getAllByRole("button")).toHaveLength(3);
  expect(reads.filter((r) => r.includes("/monthly?")).at(-1)).toContain(
    "reporting_month_id=10&reporting_month_id=11",
  );
});
it("keeps the new screen on a bare entry and uses server totals with opposite period signs", async () => {
  const reads = setup(undefined, (w) => {
    if (w.months === 1) {
      w.totals.result.known_kopecks = "-12345";
      w.totals.result.coverage = "partial";
      w.totals.result.estimate = true;
      w.totals.result.reason_codes = ["booked_income_incomplete", "booked_income_incomplete"];
      w.totals.price_change = {
        ...w.totals.price_change,
        known_kopecks: null,
        coverage: "unavailable",
      };
    }
  });
  const month = await screen.findByRole("combobox", { name: "Отчётный месяц" }, { timeout: 4000 });
  expect(month).toHaveValue("11");
  expect(within(month).getAllByRole("option")).toHaveLength(2);
  const table = await screen.findByRole("table", { name: "Результат по инструментам" });
  expect(table).toHaveTextContent("290 000");
  fireEvent.change(month, { target: { value: "10" } });
  expect(screen.getByTestId("location")).toHaveTextContent("view=results");
  expect(screen.getByTestId("location")).toHaveTextContent("month=10");
  fireEvent.click(await screen.findByRole("button", { name: /октябрь/i }));
  const metrics = await screen.findByRole("region", { name: "Главные показатели доходности" });
  expect(metrics).toHaveTextContent("−123");
  expect(metrics).toHaveTextContent("Нет оценки изменения цены");
  expect(metrics).toHaveTextContent("известная часть");
  const legend = screen.getByText(/\* — известная часть/);
  expect(legend).toHaveTextContent("≈ — оценка");
  expect(screen.getByText("Подтверждены не все выплаты.")).not.toBeVisible();
  await userEvent.setup().click(legend);
  expect(screen.getByText("Подтверждены не все выплаты.")).toBeVisible();
  expect(screen.getByText(/0 ₽ означает/)).toBeVisible();
  expect(screen.queryByText("Результат по месяцам")).toBeNull();
  expect(reads.every((r) => r.startsWith("GET "))).toBe(true);
  expect(reads.filter((r) => r.includes("/holdings"))).toEqual([
    "GET /api/returns/investment-results/holdings",
  ]);
  expect(reads.some((r) => r.includes("/returns/overall"))).toBe(false);
});
it("separates observed, booked and deposit dates if only payouts survive", async () => {
  setup("/v2/returns?view=results&month=11&months=12", (w) => {
    if (w.months !== 12) return;
    w.totals.result.coverage = "partial";
    w.totals.result.known_kopecks = "109841";
    w.totals.payouts.known_kopecks = "89841";
    w.totals.price_change.coverage = "unavailable";
    w.totals.price_change.known_kopecks = null;
    w.income_sources = {
      statement: {
        known_kopecks: "100000",
        count: 13,
        months: 12,
        first: "2030-12-15",
        last: "2031-11-15",
      },
      booked: {
        known_kopecks: "80000",
        count: 9,
        months: 8,
        first: "2031-04-15",
        last: "2031-11-15",
      },
      deposit: {
        known_kopecks: "9841",
        count: 8,
        months: 8,
        first: "2031-04-30",
        last: "2031-11-30",
      },
    };
  });
  fireEvent.click(await screen.findByRole("button", { name: /Выплаты за доступные даты/ }));
  const detail = await screen.findByRole("dialog", { name: "Выплаты за доступные даты" });
  expect(detail).toHaveTextContent("13 выплат · 12 мес. · 15.12.2030 – 15.11.2031");
  expect(detail).toHaveTextContent("9 выплат · 8 мес. · 15.04.2031 – 15.11.2031");
  expect(detail).toHaveTextContent("8 записей · 8 мес. · 30.04.2031 – 30.11.2031");
  expect(detail).toHaveTextContent(/Разница по бумагам.*\+200/);
  expect(detail).toHaveTextContent("1 098,41 ₽");
});
it("keeps both accounts under one ISIN without aggregating their rates", async () => {
  setup("/v2/returns?view=results&month=11&months=1");
  const table = await screen.findByRole("table", { name: "Результат по инструментам" });
  const row = within(table).getByRole("row", { name: /Север/ });
  expect(row).toHaveTextContent("25 000");
  expect(row).toHaveTextContent("2 счёта");
  expect(row).not.toHaveTextContent("%");
  fireEvent.click(within(row).getByRole("button", { name: /Север/ }));
  const panel = screen.getByRole("dialog");
  expect(panel).toHaveTextContent("Вместе по счетам");
  expect(panel).toHaveTextContent("19 000");
  expect(panel).toHaveTextContent("6 000");
  expect(panel).toHaveTextContent("Изменение цены");
  expect(panel).not.toHaveTextContent("%");
  const links = within(panel).getAllByRole<HTMLAnchorElement>("link");
  const cards = links.map((link) => new URL(link.href).searchParams);
  expect(cards.map((card) => card.get("detail_scope"))).toEqual(["account:1", "account:2", null]);
  for (const card of cards)
    expect(card.get("back")).toBe("/v2/returns?view=results&month=11&months=1");
});
it("returns from a deep-linked result to its actual page without reopening the panel", async () => {
  const list = "/v2/returns?view=results&month=11&months=12&filter=positive&order=impact&asc=1";
  setup(`${list}&instrument=isin%3ARU000SYN0001#result-table`, pagedResults);
  const panel = await screen.findByRole("dialog", { name: "Север" });
  const card = within(panel).getByRole<HTMLAnchorElement>("link", { name: /Карточка бумаги/ });
  expect(new URL(card.href).searchParams.get("back")).toBe(`${list}&page=2#result-table`);
});
it("preserves the newly selected period while filters and sorting change in the same render", async () => {
  setup("/v2/returns?view=results&month=11&months=12");
  await screen.findByRole("table", { name: "Результат по инструментам" });
  const period = screen.getByRole("button", { name: "3 мес." });
  const asset = screen.getByRole("combobox", { name: "Класс активов" });
  const order = screen.getByRole("combobox", { name: "Сортировать по" });
  act(() => {
    fireEvent.click(period);
    fireEvent.change(asset, { target: { value: "bond" } });
    fireEvent.change(order, { target: { value: "name" } });
  });
  expect(screen.getByTestId("location")).toHaveTextContent(
    "month=11&months=3&asset_class=bond&order=name&asc=1",
  );
  expect(await screen.findByRole("table", { name: "Результат по инструментам" })).toHaveTextContent(
    "25 000",
  );
});

it("keeps search, sign, order and page when the browser has moved ahead of two intermediate renders", async () => {
  const { client } = setupApi(pagedResults);
  const original = { state: history.state, href: location.href };
  try {
    history.replaceState(null, "", "/v2/returns?view=results&month=11&months=12&order=impact");
    const browser = createBrowserHistory();
    // Commit older locations on purpose, independently of how fast React runs on CI.
    const route = (entry = browser.location) => (
      <QueryClientProvider client={client}>
        <Router navigator={browser} location={entry} navigationType={browser.action}>
          <UiV2ReturnsEntry />
        </Router>
      </QueryClientProvider>
    );
    const { rerender } = render(route());
    const input = await screen.findByRole("searchbox", { name: /тикеру/ }, { timeout: 4000 });
    const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
    fireEvent.change(input, { target: { value: "syn" } });
    const search = browser.location;
    click("В плюсе 27");
    const filtered = browser.location;
    rerender(route(search));
    click("Изменить направление сортировки");
    rerender(route(filtered));
    await screen.findByRole("button", { name: "Следующая страница" });
    click("Следующая страница");
    expect(Object.fromEntries(new URLSearchParams(browser.location.search))).toMatchObject({
      q: "syn",
      filter: "positive",
      order: "impact",
      asc: "1",
      page: "2",
    });
    rerender(route());
    expect(screen.getByRole("button", { name: /Север/ })).toBeVisible();
    // An outgoing control must not overwrite an unrelated report link already in history.
    const linked = "?view=results&month=10&months=1&filter=negative";
    browser.replace(`/v2/returns${linked}`);
    click("Изменить направление сортировки");
    expect(browser.location.search).toBe(linked);
    rerender(route());
    expect(await screen.findByRole("button", { name: "В минусе 2" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("searchbox")).toHaveValue("");
    browser.replace("/v2/income?month=10");
    click("Изменить направление сортировки");
    expect(browser.location).toMatchObject({ pathname: "/v2/income", search: "?month=10" });
  } finally {
    history.replaceState(original.state, "", original.href);
  }
});

it.each([
  ["instrument_result_date_mismatch", "Даты расчёта не совпадают с границами выбранного периода."],
  ["source_snapshot_overlap_unproven", "Данные по счёту могут пересекаться с уже учтёнными."],
  ["canonical_snapshot_overlap_unproven", "Данные по счёту могут пересекаться с уже учтёнными."],
  ["snapshot_account_already_covered_by_source", "Данные этого счёта уже учтены по выписке."],
  ["unrecognized_external_reason", ""],
])(
  "explains an excluded gold valuation using only its actual reason %s",
  async (reason, expected) => {
    setup("/v2/returns?view=results&month=11&months=1&instrument=gold%3A1%3A101", (w) => {
      const source = w.positions?.[0];
      if (!source) throw Error("missing fixture position");
      const missing = {
        known_kopecks: null,
        estimate: false,
        coverage: "unavailable" as const,
        reason_codes: [reason],
      };
      const totals = {
        result: missing,
        price_change: missing,
        payouts: { ...missing, coverage: "not_applicable" as const, reason_codes: [] },
      };
      const end = reason === "instrument_result_date_mismatch" ? "2031-11-29" : w.period.end;
      const id = "gold:1:101",
        label = "Золото";
      w.positions = [
        {
          ...source,
          id,
          label,
          asset_class: "gold",
          method: "clean_gold_history",
          isin: null,
          period: { ...w.period, end },
          valuation_date: end,
          price_date: end,
          components: {},
          totals,
          excluded_result: { included: false, amount_kopecks: "3000", reason_codes: [reason] },
        },
      ];
      const group = { id, label, position_ids: [id], totals };
      w.instruments = [{ ...group, sign: "unknown", rank_eligible: false, closed: null }];
      w.accounts = [{ ...group, id: source.account, label: "Счёт 1" }];
      w.classes = [{ ...group, id: "gold" }];
      w.totals = totals;
    });
    const panel = await screen.findByRole("dialog");
    const note = within(panel).getByText(/исключена из итога/);
    expect(note.textContent?.replace(/\s+/g, " ").trim()).toBe(
      `Сумма +30 ₽ исключена из итога. ${expected}`.trim(),
    );
    if (reason === "instrument_result_date_mismatch") {
      expect(panel).toHaveTextContent("Оценка результата на 29.11.2031");
      expect(panel).not.toHaveTextContent("пересека");
    }
  },
);

it("warns about a short XIRR beside the value and requests precisely the selected scope", async () => {
  const reads = setup(
    "/v2/returns?view=results&month=11&months=1&account=account%3A2&asset_class=stock",
  );
  await screen.findByText(/Приведено к году по короткому периоду. Это не прогноз/);
  const rate = screen.getByRole("button", { name: /Доходность · XIRR/ });
  expect(rate).toHaveTextContent(/1\s?352,7/);
  expect(reads).toContain(
    "GET /api/returns/asset-result?asset_class=stock&scope=account%3A2&start=2031-10-31&end=2031-11-30",
  );
  expect(screen.getByRole("table", { name: "Результат по инструментам" })).not.toHaveTextContent(
    "Север",
  );
});
it("does not silently replace an explicit draft with the latest closed report", async () => {
  const reads = setup("/v2/returns?view=results&month=12");
  expect(await screen.findByText("Закрытый отчёт не найден")).toBeVisible();
  expect(reads.some((r) => r.includes("investment-results"))).toBe(false);
});

it("opens Home sign links on the same rows, keeps zero distinct and counts closed positions once", async () => {
  const link = resultTableLink(11, 12, "negative");
  expect(link).toBe(
    "/v2/returns?view=results&month=11&months=12&filter=negative&order=impact#result-table",
  );
  const reads = setup(link, mixedResults);
  const table = await screen.findByRole("table", { name: "Результат по инструментам" });
  const filter = (name: string) => screen.getByRole("button", { name });
  const rows = () => within(table).getAllByRole("row").slice(1, -2);
  expect(filter("В минусе 2")).toHaveAttribute("aria-pressed", "true");
  expect(rows()).toHaveLength(2);
  expect(rows()[0]).toHaveTextContent(/Золото.*≈.*−400 001.*известная часть/);
  expect(rows()[1]).toHaveTextContent(/Запад.*Позиция закрыта/);
  const selected = () => within(table).getByRole("row", { name: /Итог выборки/ });
  expect(selected()).toHaveTextContent(/25 000.*≈.*−435 001.*известная часть/);
  expect(within(selected()).getByTitle(/435\s000,98/)).toBeVisible();
  expect(within(table).getByRole("row", { name: /Итог периода/ })).toHaveTextContent("−144 501");
  fireEvent.click(filter("Закрытые 1"));
  expect(rows()).toHaveLength(1);
  expect(rows()[0]).toHaveTextContent("Запад");
  fireEvent.click(filter("Без оценки 1"));
  expect(rows()[0]).toHaveTextContent(/Восток.*Без оценки/);
  expect(selected()).not.toHaveTextContent("0 ₽");
  fireEvent.click(filter("Ноль 1"));
  expect(rows()[0]).toHaveTextContent(/Вклад.*Отчёт 30.11.2031.*0 ₽/);
  expect(selected()).toHaveTextContent("0 ₽");
  fireEvent.click(filter("В плюсе 2"));
  expect(rows()[0]).toHaveTextContent(/Север.*2 счёта/);
  expect(rows()[1]).toHaveTextContent(/Вклад.*31.10.2031/);
  expect(selected()).toHaveTextContent(/145 500.*290 500/);
  expect(screen.getByText(/каждая запись на дату отчёта/)).toBeVisible();
  fireEvent.click(filter("Известные 5"));
  expect(rows()).toHaveLength(5);
  expect(rows()[4]).toHaveTextContent("0 ₽");
  fireEvent.click(filter("Все 6"));
  const order = screen.getByRole("combobox", { name: "Сортировать по" });
  expect(order).toHaveValue("impact");
  fireEvent.click(filter("Изменить направление сортировки"));
  expect(within(table).getAllByRole("row")[1]).toHaveTextContent("0 ₽");
  expect(within(table).getAllByRole("row")[6]).toHaveTextContent("Без оценки");
  expect(
    reads.filter((read) => read.includes("view=detail") || read.includes("detail_month_id=")),
  ).toHaveLength(1);
  expect(reads).not.toContain("GET /api/instruments");
});

it("keeps a coupon-only closed bond out of profit filters and result sorting", async () => {
  setup("/v2/returns?view=results&month=11&months=1&order=impact", (w) => {
    const group = w.instruments?.find((row) => row.label === "Запад");
    const position = w.positions?.find((row) => row.label === "Запад");
    if (!group || !position) return;
    group.sign = "unknown";
    group.rank_eligible = false;
    group.closed = position.closed = true;
    for (const row of [position, group]) {
      row.totals.price_change = {
        known_kopecks: null,
        coverage: "unavailable",
        estimate: false,
        reason_codes: ["clean_trades_incomplete"],
      };
      row.totals.result = {
        ...row.totals.payouts,
        coverage: "partial",
        reason_codes: ["trade_nkd_basis_unknown", "source_execution_not_accepted"],
      };
    }
  });
  const table = await screen.findByRole("table", { name: "Результат по инструментам" });
  const last = () => within(table).getAllByRole("row")[5];
  expect(last()).toHaveTextContent(/Запад.*6 000.*Только выплаты/);
  expect(last()).not.toHaveTextContent("+6 000");
  const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
  click("Изменить направление сортировки");
  expect(last()).toHaveTextContent("Запад");
  click("В плюсе 3");
  expect(table).not.toHaveTextContent("Запад");
  click("Известные 4");
  expect(table).not.toHaveTextContent("Запад");
  click("Закрытые 1");
  expect(table).toHaveTextContent("Запад");
  click("Без оценки 1");
  fireEvent.click(within(table).getByRole("button", { name: /Запад/ }));
  const panel = within(screen.getByRole("dialog"));
  expect(panel.getByText(/Сделка есть в выписке/)).toHaveTextContent(/НКД.*дату поставки/);
  expect(panel.getByRole("link", { name: /История владения/ })).toHaveAttribute(
    "href",
    expect.stringContaining("RU000SYN0003"),
  );
});

it("retains window-level gaps when search matches every present row", async () => {
  setup("/v2/returns?view=results&month=11&months=12&q=syn", (w) => {
    w.totals.result.coverage = "partial";
  });
  const selected = await screen.findByRole("row", { name: /Итог выборки/ });
  expect(selected).toHaveTextContent(/5 строк.*425 000.*известная часть/);
});

it("keeps archive history separate from missing valuations and current-period sales", async () => {
  setup(resultTableLink(11, 12, "unknown"), mixedWithArchive);
  const table = await screen.findByRole("table", { name: "Результат по инструментам" });
  expect(screen.getByRole("button", { name: "Без оценки 1" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(table).toHaveTextContent("Восток");
  expect(table).not.toHaveTextContent("Маяк");
  fireEvent.click(screen.getByRole("button", { name: "Закрытые 2" }));
  expect(table).toHaveTextContent(/Запад.*Маяк/);
  fireEvent.click(screen.getByRole("button", { name: "Архивные 1" }));
  expect(table).not.toHaveTextContent(/Запад|Без оценки/);
  expect(table).toHaveTextContent(/Маяк.*Архивная позиция.*Вне периода/);
  expect(within(table).getByRole("row", { name: /Итог выборки/ })).not.toHaveTextContent("0 ₽");
  fireEvent.click(within(table).getByRole("button", { name: /Маяк/ }));
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveTextContent(/не было операций и выплат/);
  const card = within(dialog).getByRole("link", { name: /Карточка бумаги/ });
  expect(card).toHaveAttribute("href", expect.stringContaining("RU000SYN0008"));
  expect(new URL((card as HTMLAnchorElement).href).searchParams.get("back")).toContain(
    "filter=archived",
  );
});

it("sorts every visible column by its own exact value and keeps multi-account rates separate", async () => {
  const { client } = setupApi(mixedResults);
  client.setQueryData(holdingsQuery.queryKey, observedHoldings());
  client.setQueryData(
    ["deposits", 11],
    [
      {
        id: 72,
        account_id: 1,
        reporting_month_id: 11,
        annual_rate: "10.00",
        balance: { amount: "90071992547409.92", currency: "RUB" },
      },
    ],
  );
  mountResults("/v2/returns?view=results&month=11&months=12&order=impact", client);
  const table = await screen.findByRole("table", { name: "Результат по инструментам" });
  const order = screen.getByRole("combobox", { name: "Сортировать по" });
  const arrow = screen.getByRole("button", { name: "Изменить направление сортировки" });
  const header = (name: string) => within(table).getByRole("columnheader", { name });
  const button = (name: string) => within(header(name)).getByRole("button");
  const rows = () => within(table).getAllByRole("row").slice(1, -1);
  const user = userEvent.setup();
  expect(header("Результат")).toHaveAttribute("aria-sort", "other");
  const sort = async (name: string, key: string, ascending = false) => {
    const control = button(name);
    control.focus();
    await user.keyboard("{Enter}");
    expect(control).toHaveFocus();
    expect(order).toHaveValue(key);
    expect(header(name)).toHaveAttribute("aria-sort", ascending ? "ascending" : "descending");
    expect(arrow).toHaveTextContent(ascending ? "↑" : "↓");
  };
  await sort("Актив", "name", true);
  expect(rows()[0]).toHaveTextContent("Вклад");
  await user.keyboard(" ");
  expect(rows()[0]).toHaveTextContent("Север");
  await sort("Счёт", "account", true);
  expect(rows()[0]).toHaveTextContent(/Север.*2 счёта/);
  await user.click(arrow);
  expect(header("Счёт")).toHaveAttribute("aria-sort", "descending");
  expect(rows().at(-1)).toHaveTextContent(/Север.*2 счёта/);
  for (const [title, key] of [
    ["Стоимость", "value"],
    ["Годовых", "rate"],
  ]) {
    await sort(title, key);
    expect(rows()[0]).toHaveTextContent("Запад");
    expect(rows()[1]).toHaveTextContent(/Вклад.*30.11/);
    expect(rows()[2]).toHaveTextContent("Восток");
    expect(rows().at(-1)).toHaveTextContent(/Север.*2 счёта.*По счетам/);
    await user.keyboard(" ");
    expect(rows()[0]).toHaveTextContent("Восток");
    expect(rows()[2]).toHaveTextContent("Запад");
    expect(rows().at(-1)).toHaveTextContent("Север");
  }
  await sort("Выплаты", "payouts");
  expect(rows()[0]).toHaveTextContent("Север");
  expect(rows()[3]).toHaveTextContent(/Вклад.*30.11/);
  await user.click(arrow);
  expect(rows()[0]).toHaveTextContent(/Вклад.*30.11/);
  expect(rows()[3]).toHaveTextContent("Север");
  await sort("Результат", "result");
  expect(rows()[0]).toHaveTextContent("Север");
  expect(rows().at(-1)).toHaveTextContent("Восток");
  await user.keyboard(" ");
  expect(rows()[0]).toHaveTextContent("Золото");
  expect(rows().at(-1)).toHaveTextContent("Восток");
  await user.selectOptions(order, "account");
  expect(header("Счёт")).toHaveAttribute("aria-sort", "ascending");
  expect(screen.getByTestId("location")).toHaveTextContent("order=account&asc=1");
});

it("searches by ticker, label or ISIN, resets an empty match and retries catalogue failures", async () => {
  const hold = deferred();
  let fail = true;
  const reads = setup(resultTableLink(11, 1, "positive"), undefined, undefined, async () => {
    await hold.promise;
    return fail
      ? new Response(null, { status: 503 })
      : Response.json([{ id: 101, name: "Северные акции", ticker: "SYN1", isin: "RU000SYN0001" }]);
  });
  const input = await screen.findByRole("searchbox", { name: /тикеру/ });
  const search = (value: string) => fireEvent.change(input, { target: { value } });
  search("syn1");
  expect(await screen.findByText(/Ищем в справочнике/)).toBeVisible();
  expect(screen.queryByText(/Совпадений нет/)).toBeNull();
  hold.resolve();
  const warning = await screen.findByRole("alert");
  expect(warning).toHaveTextContent(/Поиск по тикерам/);
  fail = false;
  fireEvent.click(within(warning).getByRole("button", { name: "Повторить" }));
  const table = await screen.findByRole("table", { name: "Результат по инструментам" });
  expect(table).toHaveTextContent(/Север.*2 счёта/);
  expect(table).not.toHaveTextContent("Восток");
  search("вОСТ");
  expect(table).toHaveTextContent("Восток");
  search("ru000syn0005");
  expect(table).toHaveTextContent("Центр");
  search("запад");
  expect(screen.getByText(/Совпадений нет/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Сбросить поиск и фильтр" }));
  expect(input).toHaveValue("");
  expect(screen.getByTestId("location")).toHaveTextContent("month=11&months=1&order=impact");
  expect(screen.getByRole("button", { name: "Все 5" })).toHaveAttribute("aria-pressed", "true");
  expect(reads.filter((r) => r.includes("view=detail"))).toHaveLength(1);
});

it("keeps integer kopecks beyond safe Number precision on every page, including partial offsets", () => {
  const source = investmentResultsFixture().windows[0].instruments?.[0];
  if (!source) throw Error("missing fixture");
  const rows = Array.from({ length: 27 }, (_, i) => ({
    group: {
      ...source,
      id: String(i),
      sign: i === 0 ? ("negative" as const) : ("positive" as const),
      totals: {
        ...source.totals,
        result: {
          ...source.totals.result,
          known_kopecks: i === 0 ? "-9007199254740993" : i === 1 ? "9007199254740992" : "1",
          coverage: i === 0 ? ("partial" as const) : ("complete" as const),
        },
      },
    },
    holdings: [],
  }));
  const page = (n: number) =>
    selectResults(rows, new URLSearchParams(`filter=known&order=impact&page=${n}`), []);
  expect(
    page(1)
      .visible.slice(0, 2)
      .map((r) => r.group.id),
  ).toEqual(["0", "1"]);
  expect(page(1).visible).toHaveLength(25);
  expect(page(2).visible).toHaveLength(2);
  expect(page(2).totals).toEqual(page(1).totals);
  expect(page(2).totals?.result).toMatchObject({ known_kopecks: "24", coverage: "partial" });
});

it("keeps the only linked account and other methods visible without a flow-day price", async () => {
  const end = "2032-11-30";
  const estimate = {
    status: "unavailable",
    method: "daily_twrr",
    reason: "missing_price",
    value: null,
    pnl_kopecks: "12345",
    opening_kopecks: "10000",
    closing_kopecks: "22345",
    warnings: [],
    flow_dates: [],
    net_funding_kopecks: "0",
    gifts_kopecks: "0",
    xirr_period: "0.025",
    modified_dietz: "0.023",
    missing_date: "2032-11-04",
  };
  const body = {
    end,
    groups: [
      {
        label: "Только ИИС",
        account_ids: [7],
        rows: ["year", "month", "quarter"].map((kind) => ({
          kind,
          start: "2032-09-30",
          end,
          exact_twrr:
            kind === "month" ? { basis: "statement_no_external_flows", value: "0" } : null,
          estimate,
        })),
      },
    ],
  };
  const fetch = vi.fn(
    async () =>
      new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } }),
  );
  vi.stubGlobal("fetch", fetch);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <StatementCalendar end={end} back="/v2/returns" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByRole("heading", { name: /Только ИИС/ })).toBeVisible();
  const grid = within(screen.getByRole("table"));
  expect(grid.getByText(/Октябрь – ноябрь/)).toBeVisible();
  expect(grid.getAllByText(/123,45/)).toHaveLength(2);
  expect(grid.getAllByText(/2,50?%/)).toHaveLength(2);
  expect(screen.getByRole("button", { name: /Загрузить цены/ })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Месяцы" }));
  expect(grid.getByText("Ноябрь")).toBeVisible();
  expect(grid.getByRole("columnheader", { name: "Точная TWRR" })).toBeVisible();
  expect(
    within(grid.getByText("Ноябрь").closest("tr") as HTMLElement).getByText(/^0,00?%$/),
  ).toBeVisible();
  expect(fetch).toHaveBeenCalledTimes(1);
});

function observedHoldings(): InvestmentHoldings {
  return {
    contract_version: "investment_holdings_v1",
    instruments: ["1", "2", "3"].map((suffix, i) => ({
      isin: `RU000SYN000${suffix}`,
      aggregate: {
        current_value: { value: "10000", status: "supported", reason_codes: [], assumptions: [] },
      },
      accounts: [
        {
          canonical_account_id: 1,
          scope: "account:1",
          valuation_date: "2031-11-28",
          current_value: m(["9007199254740994", "0", "9007199254740993"][i]),
          xirr: {
            method: "xirr",
            annualized: true,
            status: "supported",
            reason_codes: [],
            assumptions: [],
            value: ["0.9", "-1e-8", "0.100000000000000001"][i],
            start_date: null,
            end_date: "2031-11-28",
            invested_kopecks: null,
            holding_days: null,
            weighted_holding_days: null,
          },
        },
      ],
    })),
  };
}

it("matches observed dates and account identity independently and hides invalidated data", async () => {
  const { client } = setupApi();
  const data = observedHoldings();
  const [north, east, west] = data.instruments;
  north.accounts.push({ ...north.accounts[0], scope: "account:2", canonical_account_id: 9 });
  east.accounts[0].xirr.end_date = "2031-11-29";
  west.accounts[0].valuation_date = "2031-11-29";
  client.setQueryData(holdingsQuery.queryKey, data);
  mountResults("/v2/returns?view=results&month=11&months=12", client);
  const table = await screen.findByRole(
    "table",
    { name: "Результат по инструментам" },
    { timeout: 4000 },
  );
  const row = (name: RegExp) => within(table).getByRole("row", { name });
  const cost = (name: RegExp) => within(row(name)).getAllByRole("cell")[1];
  expect(cost(/Север/)).toHaveTextContent("По счетам");
  expect(cost(/Восток/)).toHaveTextContent(/^0\s*₽$/);
  expect(row(/Восток/)).not.toHaveTextContent("XIRR");
  expect(row(/Запад/)).toHaveTextContent("XIRR");
  expect(cost(/Запад/)).toHaveTextContent("—");
  await act(async () =>
    client.invalidateQueries({ queryKey: holdingsQuery.queryKey, refetchType: "none" }),
  );
  expect(table).not.toHaveTextContent(/Стоимость|Годовых|XIRR/);
});

it("follows the saved paper to its new page after delayed rate sorting", async () => {
  const { client } = setupApi(pagedResults);
  const fetchApi = globalThis.fetch;
  const hold = deferred();
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).includes("/holdings")) {
      await hold.promise;
      return Response.json(observedHoldings());
    }
    return fetchApi(input, init);
  });
  const path = "/v2/returns?view=results&month=11&months=12&order=rate&page=2";
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
      unobserve() {}
    },
  );
  const focusId = "result-row-isin:RU000SYN0003";
  const here = location.href;
  history.replaceState(null, "", `${path}&instrument=isin%3ARU000SYN0003`);
  rememberInstrumentScroll(undefined, { path, focusId });
  history.replaceState(null, "", here);
  mountResults(path, client);
  await screen.findByRole("table", { name: "Результат по инструментам" });
  expect(screen.getByTestId("location")).toHaveTextContent("page=2");
  await act(async () => hold.resolve());
  await vi.waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("page=1"));
  expect(document.getElementById(focusId)).toHaveFocus();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("includes hidden instruments when sorting the entire result by observed XIRR", async () => {
  const { client } = setupApi(pagedResults);
  client.setQueryData(holdingsQuery.queryKey, observedHoldings());
  mountResults("/v2/returns?view=results&month=11&months=12&order=impact", client);
  const table = await screen.findByRole(
    "table",
    { name: "Результат по инструментам" },
    { timeout: 4000 },
  );
  expect(table).not.toHaveTextContent("Запад");
  fireEvent.click(within(table).getByRole("button", { name: "Годовых" }));
  expect(within(table).getAllByRole("row")[1]).toHaveTextContent(/Запад.*XIRR/);
});
