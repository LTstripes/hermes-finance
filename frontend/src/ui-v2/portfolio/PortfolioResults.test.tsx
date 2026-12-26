import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { it, afterEach, beforeEach, vi, expect } from "vitest";
import type {
  InvestmentMonths,
  InvestmentAssetClass,
  InvestmentWindow,
} from "../../api/investmentResults";
import { investmentResultsFixture } from "../../test/investmentResultsFixture";
import { availableReserve } from "../availableReserve";
import { overallFixture } from "../returns/overallFixtures";
import { UiV2ReturnsEntry } from "../UiV2Entry";
import { matchingRates } from "./ResultFigures";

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
function setup(
  path = "/v2/returns",
  modify?: (w: InvestmentWindow) => void,
  monthly?: (data: unknown[]) => Promise<Response>,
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
      else if (pathname === "/api/returns/overall") data = overallFixture();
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
        if (monthly) return monthly(values);
        data = values;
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
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Probe />
        <UiV2ReturnsEntry />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return reads;
}
function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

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
  expect(reads.filter((r) => r.includes("/monthly?"))).toEqual(
    Array(2).fill("GET /api/returns/investment-results/monthly?reporting_month_id=10"),
  );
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
  const href = within(panel)
    .getByRole("link", { name: /Карточка бумаги/ })
    .getAttribute("href");
  expect(new URL(href ?? "", "http://localhost").searchParams.get("back")).toContain(
    "instrument=isin%3ARU000SYN0001",
  );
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
