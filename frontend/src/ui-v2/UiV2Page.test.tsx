import {
  investmentResultsFixture,
  mixedResults,
  mixedWithArchive,
} from "../test/investmentResultsFixture";
import { homeSpendingFixture } from "../test/homeSpendingFixture";
import { totalIncomeFixture } from "../test/totalIncomeFixture";
import { onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Suspense } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createQueryClient, queryKeys } from "../queryClient";
import type { CapitalGrowth } from "../api/capitalGrowth";
import { rub } from "../lib/money";
import { confirmSourceReturnProof } from "../api/sourceReturns";
import { UiV2Shell } from "./UiV2Shell";
import {
  makeUiV2CapitalHistory,
  makeUiV2Comparison,
  makeUiV2Goals,
  makeUiV2Workflow,
  uiV2Accounts,
  uiV2Months,
} from "../test/uiV2Fixtures";
import { UiV2ErrorBoundary, UiV2LoadingFallback } from "./UiV2Entry";
import UiV2Page from "./UiV2Page";
vi.unmock("./UiV2MonthPlate");

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="test-location">{`${location.pathname}${location.search}`}</output>;
}

function setup(path = "/v2") {
  const client = createQueryClient();
  const reads: string[] = [];
  const state = {
    months: uiV2Months,
    comparison: makeUiV2Comparison(),
    capital: makeUiV2CapitalHistory(),
    income: totalIncomeFixture(),
    spending: homeSpendingFixture(),
    goals: makeUiV2Goals(),
    workflow: makeUiV2Workflow(),
    investments: investmentResultsFixture({ reportingMonthId: 91 }),
    returnsWait: null as Promise<void> | null,
    returnsError: false,
    monthsError: false,
    comparisonError: false,
    growthError: false,
    growthWait: null as Promise<void> | null,
    history: null as CapitalGrowth | null,
    historyReportId: 91,
    comparisonWait: null as Promise<void> | null,
    capitalError: false,
    incomeWait: null as Promise<void> | null,
    passiveError: false,
    goalsWait: null as Promise<void> | null,
    goalsError: false,
    workflowError: false,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const url = new URL(String(input), "http://localhost");
      const method = options?.method ?? "GET";
      reads.push(`${method} ${url.pathname}${url.search}`);
      if (method !== "GET") throw new Error(`Unexpected write: ${method}`);
      let data: unknown;
      let failed = false;
      if (url.pathname === "/api/months/working-status") {
        data = {
          month: state.months.find((m) => m.status === "draft") ?? state.months[0] ?? null,
          completed_steps: 4,
          total_steps: 9,
        };
      } else if (url.pathname === "/api/months") {
        data = state.months;
        failed = state.monthsError;
      } else if (url.pathname === "/api/returns/investment-results") {
        await state.returnsWait;
        data = state.investments;
        failed = state.returnsError;
      } else if (url.pathname.startsWith("/api/spending/months/")) {
        data = state.spending;
      } else if (url.pathname === "/api/accounts") {
        data = uiV2Accounts;
      } else if (url.pathname === "/api/analytics/closed-report-comparison") {
        const comparison = structuredClone(state.comparison);
        if (url.searchParams.get("include_capital_change") === "false") {
          delete comparison.growth_sources;
          if (comparison.capital_change) comparison.capital_change = null;
        }
        data = comparison;
        await state.comparisonWait;
        if (!url.search) await state.growthWait;
        failed = state.comparisonError || (!url.search && state.growthError);
      } else if (url.pathname === "/api/analytics/capital-growth-history") {
        expect(url.search).toBe(`?reporting_month_id=${state.historyReportId}`);
        data = state.history;
        failed = !state.history;
      } else if (url.pathname === "/api/analytics/capital-composition") {
        data = state.capital;
        failed = state.capitalError;
      } else if (url.pathname === "/api/analytics/total-income") {
        if (state.incomeWait) await state.incomeWait;
        data = state.income;
        failed = state.passiveError;
      } else if (url.pathname === "/api/goals/summary") {
        expect(url.searchParams.get("reporting_month_id")).toBe("91");
        if (state.goalsWait) await state.goalsWait;
        data = state.goals;
        failed = state.goalsError;
      } else if (url.pathname === "/api/months/12/close-workflow") {
        data = state.workflow;
        failed = state.workflowError;
      } else throw new Error(`Unexpected API: ${url.pathname}`);
      return new Response(
        JSON.stringify(
          failed
            ? { error: { code: "synthetic_error", message: "Synthetic failure", details: [] } }
            : data,
        ),
        { status: failed ? 503 : 200, headers: { "Content-Type": "application/json" } },
      );
    }),
  );
  function mount() {
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          <LocationProbe />
          <Routes>
            <Route path="v2" element={<UiV2Page />} />
            <Route path="months/:monthId/close" element={<h1>Monthly Close</h1>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }
  return { client, reads, state, mount };
}

async function breakdown() {
  fireEvent.click(await screen.findByRole("button", { name: /Разбор изменения капитала/ }));
  return within(await screen.findByRole("dialog", { name: /Изменение капитала/ }));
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
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
    setTimeout(() => callback(0), 0),
  );
  vi.stubGlobal("cancelAnimationFrame", clearTimeout);
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
    configurable: true,
    value: vi.fn(),
  });
});

it("leaves the heavy returns summary unread until its section approaches the viewport", async () => {
  let notify: (near: boolean) => void = () => {};
  const observe = vi.fn();
  const disconnect = vi.fn();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
        notify = (near) => callback([{ isIntersecting: near }]);
      }
      observe = observe;
      disconnect = disconnect;
    },
  );
  const { mount, reads, state } = setup();
  let finishMain = () => {};
  state.comparisonWait = new Promise<void>((resolve) => {
    finishMain = resolve;
  });
  mount();
  await screen.findByTestId("v2-passive-actual");
  // The short placeholder layout must not latch an early intersection.
  expect(observe).not.toHaveBeenCalled();
  await act(async () => finishMain());
  await waitFor(() => expect(observe).toHaveBeenCalled());
  await act(async () => notify(false));
  expect(reads.some((read) => read.includes("/returns/investment-results"))).toBe(false);
  await act(async () => notify(true));
  expect(await screen.findByTestId("v2-home-returns-total")).toBeVisible();
  expect(disconnect).toHaveBeenCalled();
});

it("defers Returns until main widgets settle and keeps capital visible during the slow read", async () => {
  const { mount, reads, state } = setup();
  let finishMain = () => {};
  let finishReturns = () => {};
  state.comparisonWait = new Promise<void>((resolve) => {
    finishMain = resolve;
  });
  state.returnsWait = new Promise<void>((resolve) => {
    finishReturns = resolve;
  });
  mount();
  await screen.findByTestId("v2-passive-actual");
  expect(reads.some((read) => read.includes("/returns/investment-results"))).toBe(false);
  await act(async () => finishMain());
  expect(await screen.findByTestId("v2-capital")).toBeVisible();
  await waitFor(() =>
    expect(reads.some((read) => read.includes("/returns/investment-results"))).toBe(true),
  );
  expect(screen.getByText("Загружаем результат инвестиций")).toBeInTheDocument();
  await act(async () => finishReturns());
  expect(await screen.findByTestId("v2-home-returns-total")).toHaveTextContent("+12 600 ₽");
  expect(reads.some((read) => /forecast|payout-calendar/.test(read))).toBe(false);
});

it("uses backend leaders and remainder and keeps the two window controls independent", async () => {
  const { mount, reads } = setup("/v2?step=review");
  mount();
  const panel = within(await screen.findByRole("region", { name: "Результат инвестиций" }));
  expect(await panel.findByText("+12 600 ₽")).toBeVisible();
  expect(panel.getByText("+31 200 ₽")).toBeVisible();
  expect(panel.getByText("−18 600 ₽")).toBeVisible();
  expect(panel.getAllByRole("listitem")).toHaveLength(4);
  fireEvent.click(screen.getByRole("button", { name: "3 месяца" }));
  expect(panel.getByText("+12 600 ₽")).toBeVisible();
  fireEvent.click(panel.getByRole("button", { name: "12 мес." }));
  expect(panel.getByText("+425 000 ₽")).toBeVisible();
  expect(screen.getByTestId("test-location")).toHaveTextContent(
    "step=review&homeRange=3&homeResult=12",
  );
  expect(panel.getByRole("link", { name: /Все в портфеле/ })).toHaveAttribute(
    "href",
    "/v2/returns?view=results&month=91&months=12",
  );
  expect(reads.some((row) => row.includes("view=detail"))).toBe(false);
  fireEvent.click(panel.getByText("Север"));
  const dialog = within(await screen.findByRole("dialog", { name: "Вклад инструмента" }));
  expect(await dialog.findByText("Счёт 1")).toBeVisible();
  expect(dialog.getByText("Счёт 2")).toBeVisible();
  expect(dialog.getByRole("link", { name: /Инструмент в портфеле/ })).toHaveAttribute(
    "href",
    "/v2/returns?view=results&month=91&months=12&instrument=isin%3ARU000SYN0001",
  );
  fireEvent.click(dialog.getByText("Закрыть"));
  fireEvent.click(panel.getByRole("button", { name: /Ещё 1 строка/ }));
  const others = within(screen.getByRole("dialog", { name: "Другие инструменты" }));
  expect(await others.findByText(/Центр/)).toBeVisible();
  expect(others.queryByText("Север")).toBeNull();
  expect(reads.filter((row) => row.includes("view=detail"))).toHaveLength(1);
});

it("does not substitute a portfolio total for an instrument missing after a refresh", async () => {
  const { mount } = setup("/v2?homeDetail=instrument&homeInstrument=missing");
  mount();
  const dialog = within(await screen.findByRole("dialog", { name: "Вклад инструмента" }));
  expect(await dialog.findByText("Инструмент не найден за этот период")).toBeVisible();
  expect(dialog.queryByText("+12 600 ₽")).toBeNull();
});

it.each(["leaders", "classes", "counts", "archive", "sources"])(
  "rejects changed %s even when the later detail still has the same total",
  async (field) => {
    const { mount, state } = setup();
    mount();
    const panel = within(await screen.findByRole("region", { name: "Результат инвестиций" }));
    const opener = await panel.findByText("Север");
    const month = state.investments.windows[0];
    if (field === "leaders") month.leaders.reverse();
    if (field === "sources")
      month.income_sources = {
        booked: {
          known_kopecks: "3120000",
          count: 2,
          months: 1,
          first: "2031-07-09",
          last: "2031-07-14",
        },
      };
    if (field === "classes") delete month.class_results.stock;
    if (field === "archive")
      month.archived_counts = { positive: 0, negative: 0, zero: 0, unknown: 1 };
    if (field === "counts") {
      month.sign_counts.positive--;
      month.sign_counts.zero++;
    }
    fireEvent.click(opener);
    expect(await screen.findByText(/Данные изменились/)).toBeVisible();
    expect(screen.queryByText("Счёт 1")).toBeNull();
  },
);

it("orders payouts across accounts and asset classes before zeros and gaps, including a negative correction", async () => {
  const { mount, state } = setup("/v2?homeResult=12&homeDetail=payouts");
  const year = state.investments.windows[1];
  mixedResults(year);
  if (!year.instruments || !year.positions) throw Error("Missing instruments");
  year.instruments[2].totals.payouts.known_kopecks = "-1";
  year.positions[3].totals.payouts.known_kopecks = "-1";
  year.totals.payouts.known_kopecks = "14550000";
  year.positions.reverse();
  year.instruments.reverse();
  mount();
  const panel = await screen.findByRole("dialog", { name: "Выплаты" });
  await within(panel).findByText(/Север/, { selector: "summary" });
  const items = Array.from(panel.querySelectorAll("summary"));
  expect(items).toHaveLength(5);
  expect(items[0]).toHaveTextContent(/Север.*145 000/);
  expect(items[1]).toHaveTextContent(/Вклад.*500,01/);
  expect(items[2]).toHaveTextContent(/Запад.*−0,01/);
  expect(items[3]).toHaveTextContent(/Вклад.*0 ₽/);
  expect(items[4]).toHaveTextContent(/Восток.*Нет данных/);
  fireEvent.click(items[0]);
  expect(items[0].closest("details")).toHaveTextContent(/Счёт 1.*Счёт 2/);
  expect(panel).toHaveTextContent(/145 500/);
});

it("keeps negative price changes and known zeros above missing values", async () => {
  const { mount, state } = setup("/v2?homeResult=12&homeDetail=price_change");
  const year = state.investments.windows[1];
  mixedResults(year);
  if (!year.instruments) throw Error("Missing instruments");
  year.instruments[0].totals.price_change.known_kopecks = "0";
  mount();
  const panel = await screen.findByRole("dialog", { name: "Изменение цены" });
  await within(panel).findByText(/Север/, { selector: "summary" });
  const items = Array.from(panel.querySelectorAll("summary"));
  expect(items).toHaveLength(4);
  expect(items[0]).toHaveTextContent(/Север.*0 ₽/);
  expect(items[1]).toHaveTextContent(/Запад.*−60 000/);
  expect(items[2]).toHaveTextContent(/Золото.*−400 000,98/);
  expect(items[3]).toHaveTextContent(/Восток.*Нет данных/);
});

it("uses summary class amounts and row counts including unranked, closed and unknown rows", async () => {
  const { mount, reads, state } = setup("/v2?homeResult=12");
  const year = state.investments.windows[1];
  mixedWithArchive(year);
  delete year.instruments;
  delete year.positions;
  delete year.accounts;
  delete year.classes;
  mount();
  const panel = within(await screen.findByRole("region", { name: "Результат инвестиций" }));
  const total = await panel.findByTestId("v2-home-returns-total");
  expect(total).toHaveTextContent("≈ −144 501 ₽*");
  expect(total).toHaveAccessibleName(/известная часть.*оценка/);
  expect(panel.getByTitle(/−144\s500,97/)).toBeVisible();
  const expand = panel.getByText("Вклад по классам");
  fireEvent.click(expand);
  if (!expand.parentElement) throw new Error("Missing class disclosure");
  const classes = within(expand.parentElement);
  expect(classes.getByText(/31.07.2030.*31.07.2031/)).toBeVisible();
  expect(classes.getByText("Облигации").parentElement).toHaveTextContent("+255 000 ₽");
  expect(classes.getByText("Проценты по вкладам").parentElement).toHaveTextContent("+500,01 ₽");
  expect(classes.getByText("Золото").parentElement).toHaveTextContent("≈ −400 000,98 ₽*");
  expect(classes.getByText("Акции").parentElement).toHaveTextContent("— нет данных");
  expect(classes.queryByText("Прочее")).toBeNull();
  expect(panel.getAllByRole("listitem")).toHaveLength(2);
  expect(panel.getByRole("button", { name: /Ещё 3 строки/ })).toHaveTextContent("≈ −399 501 ₽");
  const status = panel.getByText(/известная часть.*оценка.*нет данных/i, { selector: "summary" });
  fireEvent.click(status);
  expect(panel.getByText(/Нет закрытых отчётов за 1 мес/)).toBeVisible();
  expect(panel.getByText(/В рейтинг входят только/)).toBeVisible();
  expect(panel.getByText("7 строк")).toBeVisible();
  expect(panel.getByText(/Каждая запись вклада/)).toBeVisible();
  for (const [name, filter] of [
    ["В плюсе 2", "positive"],
    ["В минусе 2", "negative"],
    ["Ноль 1", "zero"],
    ["Без оценки 1", "unknown"],
    ["Архивные 1", "archived"],
  ]) {
    expect(panel.getByRole("link", { name })).toHaveAttribute(
      "href",
      `/v2/returns?view=results&month=91&months=12&filter=${filter}&order=impact#result-table`,
    );
  }
  expect(reads.some((row) => row.includes("view=detail"))).toBe(false);
});

it("opens all known amounts without leaders and clears limitations when returning to a complete month", async () => {
  const { mount, state } = setup("/v2?homeResult=12");
  mixedResults(state.investments.windows[1], true);
  mount();
  const panel = within(await screen.findByRole("region", { name: "Результат инвестиций" }));
  expect(await panel.findByText(/Для рейтинга нужны/)).toBeVisible();
  expect(panel.queryByRole("list")).toBeNull();
  expect(panel.queryByRole("button", { name: /Ещё/ })).toBeNull();
  expect(panel.getByRole("link", { name: /Показать известные суммы/ })).toHaveAttribute(
    "href",
    "/v2/returns?view=results&month=91&months=12&filter=known&order=impact#result-table",
  );
  fireEvent.click(panel.getByRole("button", { name: "Июль" }));
  expect(panel.getAllByRole("listitem")).toHaveLength(4);
  expect(panel.queryByText(/Для рейтинга|известная часть|Нет закрытых отчётов/)).toBeNull();
  expect(panel.queryByRole("link", { name: /Показать известные/ })).toBeNull();
  expect(panel.getByRole("link", { name: "В плюсе 3" })).toHaveAttribute(
    "href",
    "/v2/returns?view=results&month=91&months=1&filter=positive&order=impact#result-table",
  );
});

it("keeps a loss, one sign, unknown and estimated zero distinct without manufacturing a ranking", async () => {
  const { mount, state } = setup();
  const [month, year] = state.investments.windows;
  month.leaders = month.leaders.filter((row) => row.amount_kopecks.startsWith("-"));
  month.totals.result = { ...month.totals.result, known_kopecks: "-2460000", coverage: "partial" };
  month.others = { count: 0, amount_kopecks: null, unranked_count: 0 };
  month.sign_counts = { positive: 0, negative: 2, zero: 0, unknown: 0 };
  year.leaders = [];
  year.others = { count: 1, amount_kopecks: "0", unranked_count: 1 };
  year.sign_counts = { positive: 0, negative: 0, zero: 1, unknown: 0 };
  year.totals.result = { ...year.totals.result, known_kopecks: "0", estimate: true };
  year.totals.payouts = { ...year.totals.payouts, known_kopecks: null, coverage: "unavailable" };
  mount();
  const panel = within(await screen.findByRole("region", { name: "Результат инвестиций" }));
  expect(await panel.findByTestId("v2-home-returns-total")).toHaveTextContent("−24 600 ₽*");
  expect(panel.getAllByRole("listitem")).toHaveLength(2);
  expect(panel.getByText(/известная часть/, { selector: "summary" })).toBeVisible();
  fireEvent.click(panel.getByText("12 мес."));
  expect(panel.queryByRole("list")).toBeNull();
  expect(panel.getByText("Все известные результаты равны нулю.")).toBeVisible();
  expect(panel.getByRole("link", { name: "Ноль 1" })).toBeVisible();
  expect(panel.getByRole("button", { name: /Выплаты/ })).toHaveTextContent("— нет данных");
  expect(panel.getByTestId("v2-home-returns-total")).toHaveTextContent("≈ 0 ₽");
});

it("distinguishes rows without results from an empty window and never suggests known amounts", async () => {
  const { mount, state } = setup();
  for (const w of state.investments.windows) {
    w.leaders = [];
    w.others = { count: 0, amount_kopecks: null, unranked_count: 0 };
    w.sign_counts = { positive: 0, negative: 0, zero: 0, unknown: w.months === 1 ? 1 : 0 };
    for (const amount of Object.values(w.totals)) {
      amount.known_kopecks = null;
      amount.coverage = "unavailable";
    }
    w.class_results = w.months === 1 ? { stock: w.totals.result } : {};
  }
  mount();
  const panel = within(await screen.findByRole("region", { name: "Результат инвестиций" }));
  expect(await panel.findByRole("link", { name: "Без оценки 1" })).toBeVisible();
  expect(panel.queryByText(/Показать известные суммы/)).toBeNull();
  expect(panel.getByTestId("v2-home-returns-total")).not.toHaveTextContent("0 ₽");
  fireEvent.click(panel.getByText("12 мес."));
  expect(panel.getByText("Нет данных о позициях за этот период.")).toBeVisible();
  expect(panel.queryByRole("link")).toBeNull();
  expect(panel.queryByText("Вклад по классам")).toBeNull();
});

it("keeps Returns failure local, retries and hides cached success after invalidation or failure", async () => {
  const { mount, client, state } = setup();
  state.returnsError = true;
  mount();
  const panel = await screen.findByRole("region", { name: "Результат инвестиций" });
  await within(panel).findByText("Результат временно недоступен");
  expect(screen.getByTestId("v2-capital")).toBeVisible();
  expect(within(panel).getByRole("alert")).toBeVisible();
  state.returnsError = false;
  fireEvent.click(within(panel).getByRole("button", { name: "Повторить" }));
  await screen.findByTestId("v2-home-returns-total");
  state.returnsWait = new Promise<void>(() => {});
  act(() => {
    void client.invalidateQueries({ queryKey: ["returns", "investment-results"] });
  });
  await waitFor(() => expect(screen.queryByTestId("v2-home-returns-total")).toBeNull());
  expect(screen.getByTestId("v2-capital")).toBeVisible();
});

afterEach(() => {
  onlineManager.setOnline(true);
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("leads Home with three metrics, one chart and a separate investment result", async () => {
  const { mount, reads, state } = setup();
  state.comparison.liquid_capital_net_delta_pct = "1.54";
  mount();

  expect(await screen.findByRole("heading", { name: "Обзор" })).toBeVisible();
  expect(await screen.findByTestId("v2-capital")).toBeVisible();
  expect(screen.getByTestId("v2-report-context")).toHaveTextContent(
    /Июль\s+2031 · закрыт · снимок 31\.07\.2031/,
  );
  const hero = screen.getByRole("region", { name: "Главные показатели" });
  expect(within(hero).queryAllByRole("article")).toHaveLength(0);
  expect(screen.getByTestId("v2-capital")).toHaveTextContent("2 803 900 ₽");
  expect(screen.getByTestId("v2-capital-change")).toHaveTextContent("+42 600 ₽");
  expect(screen.getByTestId("v2-capital-change")).toHaveAccessibleDescription("к маю");
  expect(screen.getByTestId("v2-capital-change-pct")).toHaveTextContent("· +1,5%");
  expect(within(hero).queryByText("Активы")).toBeNull();
  expect(within(hero).queryByText(/До цели/)).toBeNull();
  expect(screen.getByTestId("v2-passive-actual")).toHaveTextContent("20 000 ₽");
  expect(screen.getByTestId("v2-passive-average")).toHaveTextContent("20 000 ₽");
  expect(hero).toHaveTextContent("Среднее за 4 из 12 мес.");
  expect(hero).toHaveTextContent("Среднее за 3 из 12 мес.");
  expect(screen.getByRole("link", { name: "План →" })).toHaveAttribute(
    "href",
    "/v2/income/goals?month=91",
  );
  expect(screen.getByRole("link", { name: /Резервный капитал/ })).toHaveAttribute(
    "href",
    expect.stringContaining("&goal="),
  );
  expect(screen.getByRole("link", { name: "Календарь →" })).toHaveAttribute(
    "href",
    "/v2/data/payouts?month=91",
  );
  expect(screen.getByRole("link", { name: /Расходы .*ниже среднего/ })).toHaveTextContent(
    "52 000 ₽",
  );
  expect(screen.queryByText("Где лежат деньги")).toBeNull();
  expect(screen.queryByTestId("v2-capital-waterfall")).toBeNull();
  const detail = await breakdown();
  expect(detail.getByText("Вклад обязательств").nextElementSibling).toHaveAttribute(
    "data-tone",
    "negative",
  );
  expect(reads.every((read) => read.startsWith("GET "))).toBe(true);
  expect(reads).not.toContain(fullRead);
});

function growthHistory(): CapitalGrowth {
  const report = {
    amounts: {
      earned: rub("400"),
      cashback: rub("5"),
      other_income: rub("30"),
      expenses: rub("335"),
      personal_savings: rub("100"),
      passive_income: rub("150"),
      market: null,
      gold: rub("-30"),
      assets_known: rub("120"),
      valuation_difference: null,
      unexplained: rub("0"),
      debt_effect: rub("0"),
    },
    limitations: ["market"],
    first_ahead: null,
  };
  const diary = {
    ...report,
    amounts: {
      ...report.amounts,
      expenses: rub("355.01"),
      personal_savings: rub("79.99"),
      unexplained: rub("20.01"),
    },
  };
  const july = {
    start_date: "2031-06-30",
    end_date: "2031-07-31",
    seen_only_at_start: null,
    seen_only_at_end: null,
    start: rub("2803680"),
    end: rub("2803900"),
    change: rub("220"),
    months: 1,
    report,
    diary,
  };
  const june = {
    ...july,
    start_date: "2031-05-31",
    end_date: "2031-06-30",
    start: rub("2803460"),
    end: july.start,
    diary: null,
  };
  const both = {
    ...july,
    start_date: june.start_date,
    start: june.start,
    months: 2,
    diary: null,
    change: rub("440"),
    report: {
      ...report,
      limitations: ["market", "report_scope", "report_basis"],
      amounts: { ...report.amounts, personal_savings: rub("200"), assets_known: rub("240") },
    },
  };
  return {
    reporting_month_id: 91,
    points: [june, july],
    windows: [july, both],
    comparable_months: 1,
    boundary: "gap",
  };
}

it.each([
  ["report_basis", "менялся способ учёта расходов"],
  ["report_scope", "в закрытых отчётах изменился набор банковских выписок"],
])(
  "keeps historical expense and capital limitations on their own amounts and basis (%s)",
  async (reason, explanation) => {
    const { mount, state } = setup();
    const history = growthHistory();
    const may = history.points[1];
    if (!may.diary) throw new Error("Missing synthetic diary");
    may.start_date = "2031-04-30";
    may.end_date = "2031-05-31";
    state.capital.points[1].liquid_capital_net = may.start;
    state.capital.points[2].liquid_capital_net = may.end;
    may.report.amounts.market = rub("0");
    may.diary.amounts.market = rub("0");
    const common = ["partial_capital", "capital_scope"];
    may.report.limitations = [...common, reason];
    may.diary.limitations = [...common, "diary_scope", "expenses", "unexplained"];
    state.historyReportId = 90;
    state.history = { ...history, reporting_month_id: 90, points: [may], windows: [may] };
    mount();

    const chart = within(await screen.findByTestId("v2-capital-history"));
    fireEvent.click(chart.getByRole("button", { name: /Май.*2031/ }));
    const strip = await screen.findByText("Накопления", { selector: "span" });
    expect(strip).toHaveTextContent("+100 ₽");
    const panel = await breakdown();
    expect(panel.getByRole("status")).toHaveTextContent(explanation);
    expect(panel.getByRole("status")).toHaveTextContent("изменился состав счетов капитала");
    expect(panel.getByText("Изменение капитала · известная часть")).toHaveTextContent("+220 ₽");
    expect(panel.queryByText(/От активов · частично/)).toBeNull();

    fireEvent.click(panel.getByRole("button", { name: "С дневником" }));
    expect(strip).toHaveTextContent("Накопления · частично +80 ₽");
    expect(panel.getByText("Накопления · частично")).toHaveTextContent("+79,99 ₽");
    expect(panel.getByText("Не объяснено")).toHaveTextContent("+20,01 ₽");
    expect(panel.getByRole("status")).toHaveTextContent("неполный период расходов");
    expect(panel.getByRole("status")).toHaveTextContent(
      "в дневнике изменился набор банковских выписок",
    );
    expect(panel.getByRole("status")).toHaveTextContent("есть пропуски в остатках");
    expect(panel.getByRole("status")).not.toHaveTextContent(explanation);
    fireEvent.click(panel.getByRole("button", { name: "По отчёту" }));
    expect(strip).toHaveTextContent("Накопления +100 ₽");
    expect(panel.getByRole("status")).not.toHaveTextContent("неполный период расходов");
  },
);

it("loads growth on demand, reuses periods and keeps the diary independent of monthly capital", async () => {
  const { mount, reads, state } = growthSetup();
  state.history = growthHistory();
  mount();
  const section = within(await screen.findByRole("region", { name: "Накопления за период" }));
  const calls = () => reads.filter((r) => r.includes("capital-growth-history"));
  expect(calls()).toHaveLength(0);
  fireEvent.click(section.getByRole("button", { name: /Накопления и результат/ }));
  expect(await section.findByText("Итог за период")).toBeVisible();
  expect(section.getByRole("button", { name: "Те же счета капитала · 1 мес" })).toBeVisible();
  expect(section.queryByText(/впервые превысил/)).toBeNull();
  expect(section.getByText(/не все брокерские/)).toBeVisible();
  expect(section.getByText("Брокерские и ИИС без выплат").nextElementSibling).toHaveTextContent(
    "—",
  );
  fireEvent.click(section.getByRole("button", { name: "По дневнику" }));
  expect(section.getByText("Минус расходы").nextElementSibling).toHaveTextContent("355,01 ₽");
  expect(section.getByText("Изменение капитала").nextElementSibling).toHaveTextContent("+220 ₽");
  fireEvent.click(section.getByRole("button", { name: "Весь период" }));
  expect(section.queryByRole("button", { name: "По дневнику" })).toBeNull();
  expect(section.getByText(/в закрытых отчётах изменился набор банковских выписок/)).toBeVisible();
  expect(section.getByText(/менялся способ учёта расходов/)).toBeVisible();
  expect(section.getByText(/Есть пропуск/)).toBeVisible();
  fireEvent.click(section.getByRole("button", { name: /Июнь.*Накопления/ }));
  expect(screen.getByTestId("test-location")).toHaveTextContent("growthMonth=2031-06");
  expect(section.getByRole("link", { name: /К выпискам/ })).toHaveAttribute(
    "href",
    expect.stringContaining("end=2031-06-30"),
  );
  fireEvent.click(section.getByRole("button", { name: "К итогу" }));
  expect(section.getByText("Итог за период")).toBeVisible();
  expect(calls()).toHaveLength(1);
});

it("retains the capital hero on failure and rejects a history for another report", async () => {
  const { mount, state } = setup("/v2?growth=same");
  mount();
  const section = within(await screen.findByRole("region", { name: "Накопления за период" }));
  expect(await section.findByText("Не удалось сверить месяцы")).toBeVisible();
  state.history = { ...growthHistory(), reporting_month_id: 999 };
  fireEvent.click(section.getByRole("button", { name: "Повторить" }));
  expect(await section.findByText(/Отчёт изменился/)).toBeVisible();
  expect(section.queryByText("Итог за период")).toBeNull();
  expect(screen.getByTestId("v2-capital")).toBeVisible();
});

function growthSetup() {
  const app = setup();
  const basic = app.state.comparison;
  const rub = (amount: string) => ({ amount, currency: "RUB" });
  if (!basic.previous) throw new Error("Missing previous month");
  basic.previous.month = 6;
  basic.previous.snapshot_date = "2031-06-30";
  basic.previous.liquid_capital_net = rub("2763900.00");
  basic.liquid_capital_net_delta = rub("40000.00");
  basic.liquid_capital_net_delta_pct = "1.4";
  const zero = { amount: rub("0.00"), known_subtotal: rub("0.00"), items: [], reason_codes: [] };
  basic.growth_sources = {
    personal_savings: rub("50000.00"),
    investment_and_passive_income_known_subtotal: rub("-10000.00"),
  };
  basic.capital_change = {
    reporting_month_id: 91,
    previous_reporting_month_id: 90,
    period_start: "2031-07-01",
    period_end: "2031-07-31",
    component_basis: "known_subtotals",
    breakdown: null,
    reason_codes: [],
    flow_breakdown: {
      basis: "monthly_flow_v1",
      start: rub("2763900.00"),
      end: rub("2803900.00"),
      monthly_flow: rub("50000.00"),
      unexplained: rub("0.00"),
      physical_gold_revaluation: zero,
      investment_valuation_difference: zero,
      investment_market_change: {
        ...zero,
        amount: rub("-10000.00"),
        known_subtotal: rub("-10000.00"),
      },
    },
  };
  return { ...app, sources: basic.growth_sources, change: basic.capital_change, rub };
}

it("opens the matching report's income and spending on demand, retaining kopecks", async () => {
  const { state, mount, reads, sources, change } = growthSetup();
  const history = growthHistory();
  const point = history.points[1];
  point.start = rub("2763900");
  point.change = rub("40000");
  const a = point.report.amounts;
  a.earned = rub("60000");
  a.other_income = rub("30.01");
  a.expenses = rub("10035.01");
  a.personal_savings = sources.personal_savings;
  a.assets_known = sources.investment_and_passive_income_known_subtotal;
  a.passive_income = rub("0");
  a.gold = rub("0");
  a.market = rub("-10000");
  a.valuation_difference = rub("0");
  point.report.limitations = [];
  state.history = { ...history, points: [point] };
  mount();
  await waitFor(() => expect(reads).toContain(fullRead));
  expect(reads.some((url) => url.includes("capital-growth-history"))).toBe(false);
  const detail = await breakdown();
  expect((await detail.findByText("Прочие поступления")).nextElementSibling).toHaveTextContent(
    "30,01 ₽",
  );
  expect(detail.getByText("Минус расходы").nextElementSibling).toHaveTextContent("10 035,01 ₽");
  expect(detail.getByText("Изменение капитала").nextElementSibling).toHaveTextContent("+40 000 ₽");
  expect(detail.getByText("Суммы сходятся.")).toBeVisible();
  expect(detail.getByRole("link", { name: "Сверить с расходами месяца →" })).toHaveAttribute(
    "href",
    `/v2/close?month=${change.reporting_month_id}&panel=close#diary-close`,
  );
});

it("rejects mismatched savings despite matching month, dates and endpoint values", async () => {
  const { state, mount } = growthSetup();
  const history = growthHistory();
  history.points[1].start = rub("2763900");
  history.points[1].change = rub("40000");
  state.history = history;
  mount();
  const detail = await breakdown();
  expect(await detail.findByText(/Данные месяца изменились/)).toBeVisible();
  expect(detail.queryByText("Суммы сходятся.")).toBeNull();
  expect(detail.queryByText("Прочие поступления")).toBeNull();
  expect(detail.getByText("Накопления").nextElementSibling).toHaveTextContent("+50 000 ₽");
});

it("separates positive payouts from negative gold and an unknown broker revaluation", async () => {
  const { sources, change, mount, rub } = growthSetup();
  sources.passive_income_in_flow = rub("4000.00");
  sources.investment_and_passive_income_known_subtotal = rub("-6000.00");
  const flow = change.flow_breakdown!;
  flow.monthly_flow = rub("54000.00");
  flow.investment_market_change = {
    ...flow.investment_market_change,
    amount: null,
    known_subtotal: rub("0.00"),
  };
  flow.physical_gold_revaluation = {
    ...flow.physical_gold_revaluation,
    amount: rub("-10000.00"),
    known_subtotal: rub("-10000.00"),
  };
  flow.unexplained = rub("-4000.00");
  mount();
  await breakdown();
  expect(
    (await screen.findByText("Учтённый пассивный доход")).nextElementSibling,
  ).toHaveTextContent("+4 000 ₽");
  expect(screen.getByText("Золото за месяц").nextElementSibling).toHaveTextContent("−10 000 ₽");
  expect(screen.getByText("Брокерские счета без выплат").nextElementSibling).toHaveTextContent("—");
  expect(screen.queryByText(investmentLabel)).toBeNull();
});

const investmentLabel = "Инвестиции и пассивный доход";
const fullRead = "GET /api/analytics/closed-report-comparison";

it("switches the explanation with server figures without changing closed capital or passive income", async () => {
  const { state, mount, rub } = growthSetup();
  state.comparison.spending_context = {
    month: "2031-07",
    coverage_kind: "statement_only",
    status: "available",
    partial: true,
    expense_delta: rub("321.05"),
    adjusted_personal_savings: rub("49678.95"),
    adjusted_monthly_flow: rub("49678.95"),
    adjusted_unexplained: rub("321.05"),
  };
  mount();
  await breakdown();
  const toggle = await screen.findByRole("button", { name: "С дневником" });
  const before = screen.getByTestId("v2-capital").textContent;
  const passive = (await screen.findByTestId("v2-passive-actual")).textContent;
  fireEvent.click(toggle);
  expect(screen.getByText("Накопления", { selector: "dt" }).nextElementSibling).toHaveTextContent(
    "+49 678,95 ₽",
  );
  expect(screen.getByText("Не объяснено", { selector: "dt" }).nextElementSibling).toHaveTextContent(
    "+321,05 ₽",
  );
  expect(screen.getByText(/Неполный период/)).toBeInTheDocument();
  expect(screen.getByTestId("v2-capital").textContent).toBe(before);
  expect(screen.getByTestId("v2-passive-actual").textContent).toBe(passive);
  fireEvent.click(screen.getByRole("button", { name: "По отчёту" }));
  expect(screen.queryByText("Не объяснено")).toBeNull();
  expect(screen.getByText("Накопления", { selector: "dt" }).nextElementSibling).toHaveTextContent(
    "+50 000 ₽",
  );
});

it.each(["pending", "needs_review", "other_month"] as const)(
  "does not enable a %s diary on Home",
  async (status) => {
    const { state, mount, rub } = growthSetup();
    state.comparison.spending_context = {
      month: status === "other_month" ? "2031-06" : "2031-07",
      coverage_kind: "statement_only",
      status: status === "other_month" ? "available" : status,
      partial: false,
      expense_delta: rub("20"),
      adjusted_personal_savings: rub("49980"),
      adjusted_monthly_flow: rub("49980"),
      adjusted_unexplained: rub("20"),
    };
    mount();
    await breakdown();
    expect(await screen.findByText(investmentLabel)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "С дневником" })).toBeNull();
    if (status === "pending") expect(screen.getByText(/платежи в обработке/)).toBeVisible();
  },
);

it("keeps the capital hero independent and shares a signed monthly explanation on return", async () => {
  const { state, mount, reads } = growthSetup();
  let finish = () => {};
  state.growthWait = new Promise<void>((resolve) => {
    finish = resolve;
  });
  const view = mount();
  expect(await screen.findByTestId("v2-capital-change")).toHaveTextContent("+40 000 ₽");
  await waitFor(() => expect(reads).toContain(fullRead));
  expect(screen.queryByText(investmentLabel)).toBeNull();
  await act(async () => finish());
  await breakdown();
  const investment = (await screen.findByText(investmentLabel)).nextElementSibling;
  expect(investment).toHaveTextContent("−10 000 ₽");
  expect(investment).toHaveAttribute("data-tone", "negative");
  expect(screen.getByText("Накопления", { selector: "dt" }).nextElementSibling).toHaveTextContent(
    "+50 000 ₽",
  );
  expect(screen.queryByText("Не объяснено")).toBeNull();
  view.unmount();
  mount();
  await breakdown();
  expect(await screen.findByText(investmentLabel)).toBeVisible();
  expect(reads.filter((read) => read === fullRead)).toHaveLength(1);
});

it("rereads both comparisons on return after the source confirmation POST", async () => {
  const { mount, client, change, reads, rub } = growthSetup();
  const view = mount();
  await breakdown();
  await screen.findByText(investmentLabel);
  view.unmount();
  const returns = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/v2/returns"]}>
        <UiV2Shell active="returns" header="Доходность">
          Источники
        </UiV2Shell>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  vi.mocked(fetch).mockResolvedValueOnce(
    new Response(
      JSON.stringify({
        source_account: "SYNTH",
        request_id: "saved",
        proof: { status: "current" },
      }),
    ),
  );
  await act(async () => {
    await confirmSourceReturnProof(
      "SYNTH",
      {
        source_account: "SYNTH",
        version: "source_return_custody_v1",
        preview_digest: "a".repeat(64),
        form_token: "synthetic",
        source_count: 1,
        cancellation_months: [],
        table_deltas: {},
        other_table_deltas: 0,
        trigger_deltas: 0,
        financial_effects: 0,
        financial_authority: "none",
      },
      "saved",
    );
  });
  for (const key of [queryKeys.closedReportComparison, queryKeys.closedReportComparisonBasic])
    expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  returns.unmount();
  const flow = change.flow_breakdown;
  if (!flow) throw new Error("Missing flow");
  flow.investment_valuation_difference = {
    amount: rub("5.00"),
    known_subtotal: rub("5.00"),
    items: [],
    reason_codes: [],
  };
  flow.unexplained = rub("-5.00");
  mount();
  await breakdown();
  expect((await screen.findByText("Разница оценки")).nextElementSibling).toHaveTextContent("+5 ₽");
  expect(reads.filter((read) => read === fullRead)).toHaveLength(2);
  expect(reads.filter((read) => read === `${fullRead}?include_capital_change=false`)).toHaveLength(
    2,
  );
});

it("keeps one full read through Refresh and cancels it on departure", async () => {
  const { mount, reads, state, client } = growthSetup();
  const view = mount();
  await breakdown();
  await screen.findByText(investmentLabel);
  state.growthWait = new Promise<void>(() => {});
  act(() => {
    void client.invalidateQueries();
  });
  await screen.findByText("Уточняем причины изменения…");
  expect(screen.queryByText(investmentLabel)).toBeNull();
  expect(reads.filter((read) => read === fullRead)).toHaveLength(2);
  const signal = vi
    .mocked(fetch)
    .mock.calls.filter(([input]) => String(input).endsWith("/closed-report-comparison"))
    .at(-1)?.[1]?.signal;
  expect(signal?.aborted).toBe(false);
  view.unmount();
  expect(signal?.aborted).toBe(true);
});

it("skips the expensive read for a non-month-end snapshot", async () => {
  const { mount, state, reads } = growthSetup();
  if (!state.comparison.current) throw new Error("Missing current month");
  state.comparison.current.snapshot_date = "2031-07-30";
  mount();
  expect(await screen.findByText(/Для разбивки нужны снимки/)).toBeVisible();
  expect(reads).not.toContain(fullRead);
});

it.each(["0.00", "1234.00"])(
  "distinguishes missing broker results from known income %s",
  async (amount) => {
    const { mount, sources, change, rub } = growthSetup();
    const flow = change.flow_breakdown;
    if (!flow) throw new Error("Missing flow");
    flow.investment_market_change = {
      amount: null,
      known_subtotal: rub("0.00"),
      items: [{ account_id: 1, instrument_id: null, amount: null, reason_codes: [] }],
      reason_codes: [],
    };
    flow.investment_valuation_difference = flow.investment_market_change;
    sources.investment_and_passive_income_known_subtotal = rub(amount);
    flow.monthly_flow = rub(amount === "0.00" ? "50000.00" : "51234.00");
    flow.unexplained = rub(amount === "0.00" ? "-10000.00" : "-11234.00");
    mount();
    await breakdown();
    expect((await screen.findByText(investmentLabel)).nextElementSibling).toHaveTextContent(
      amount === "0.00" ? "—" : "+1 234 ₽",
    );
    expect(screen.getByText(/инвестиций.*брокерских счетов/)).toBeVisible();
    expect(screen.getByText("Разница оценки · нет данных").nextElementSibling).toHaveTextContent(
      "—",
    );
    expect(
      screen.getByText("Не объяснено", { selector: "dt" }).nextElementSibling,
    ).toHaveTextContent(amount === "0.00" ? "−10 000 ₽" : "−11 234 ₽");
  },
);

it("explains incomplete valuation by account and opens the corresponding returns period", async () => {
  const { mount, change, rub } = growthSetup();
  const flow = change.flow_breakdown;
  if (!flow) throw new Error("Missing flow");
  flow.investment_market_change = {
    amount: null,
    known_subtotal: rub("0.00"),
    items: [
      {
        account_id: uiV2Accounts[0].id,
        instrument_id: null,
        amount: null,
        reason_codes: [],
        unavailable_hint: "Сверь остатки в выписке.",
      },
    ],
    reason_codes: [],
  };
  flow.investment_market_change.items.push({
    account_id: uiV2Accounts[1].id,
    instrument_id: null,
    amount: rub("0.00"),
    reason_codes: ["capital_investment_source_estimate"],
  });
  flow.physical_gold_revaluation = {
    amount: null,
    known_subtotal: rub("0.00"),
    items: [
      {
        account_id: uiV2Accounts[0].id,
        instrument_id: 1,
        amount: null,
        reason_codes: ["capital_gold_quantity_changed_history_unproven"],
      },
    ],
    reason_codes: [],
  };
  mount();
  await breakdown();
  fireEvent.click(await screen.findByText("Расчёт по счетам"));
  const hint = await screen.findByText(/Сверь остатки в выписке/);
  await waitFor(() => expect(hint).toHaveTextContent(uiV2Accounts[0].name));
  expect(screen.getByText(/Количество золота изменилось/)).toBeVisible();
  expect(screen.getByText(/рынок.*по оценке/)).toHaveTextContent(uiV2Accounts[1].name);
  expect(
    screen.getByRole("link", { name: /Доходность за этот месяц/ }).getAttribute("href"),
  ).toContain("2031-07-31");
});

it.each(["-11.11", "0.00"])(
  "marks partial valuation even for a known subtotal of %s",
  async (value) => {
    const { mount, change, rub } = growthSetup();
    const flow = change.flow_breakdown;
    if (!flow) throw new Error("Missing flow");
    const partial = (amount: string) => ({
      amount: null,
      known_subtotal: rub(amount),
      reason_codes: [],
      items: [
        { account_id: 1, instrument_id: null, amount: rub(amount), reason_codes: [] },
        { account_id: 2, instrument_id: null, amount: null, reason_codes: [] },
      ],
    });
    flow.investment_market_change = partial("-10000.00");
    flow.investment_valuation_difference = partial(value);
    flow.unexplained = rub(value === "0.00" ? "0.00" : "11.11");
    mount();
    await breakdown();
    const basis = await screen.findByText("Разница оценки · известная часть");
    expect(basis.nextElementSibling).toHaveTextContent(value === "0.00" ? "0 ₽" : "−11,11 ₽");
  },
);

it("keeps kopecks in the hero delta and each offsetting contribution", async () => {
  const { mount, state, sources, change, rub } = growthSetup();
  const flow = change.flow_breakdown;
  if (!flow || !state.comparison.current) throw new Error("Missing flow or current month");
  flow.end = state.comparison.current.liquid_capital_net = rub("2761400.01");
  state.comparison.liquid_capital_net_delta = rub("-2499.99");
  sources.personal_savings = flow.monthly_flow = rub("100.01");
  sources.investment_and_passive_income_known_subtotal = rub("-2600.00");
  flow.investment_market_change = {
    amount: rub("-2600.00"),
    known_subtotal: rub("-2600.00"),
    items: [],
    reason_codes: [],
  };
  mount();
  await breakdown();
  await screen.findByText(investmentLabel);
  expect(screen.getByTestId("v2-capital-change")).toHaveTextContent("−2 500 ₽");
  expect(screen.getByTestId("v2-capital-change")).toHaveAttribute(
    "title",
    expect.stringMatching(/−2.499,99.₽/),
  );
  expect(screen.getByText("Накопления", { selector: "dt" }).nextElementSibling).toHaveTextContent(
    "+100,01 ₽",
  );
  expect(screen.getByText(investmentLabel).nextElementSibling).toHaveTextContent("−2 600 ₽");
});

it("points to a full refresh if reopening removed a report and its bridge", async () => {
  const { client, state, mount } = growthSetup();
  client.setQueryData(queryKeys.closedReportComparison, {
    ...state.comparison,
    availability: "previous_closed_report_unavailable",
    previous: null,
    capital_change: null,
    growth_sources: undefined,
  });
  mount();
  expect(await screen.findByText(/Данные отчётов не совпадают.*Обновить/)).toBeVisible();
  expect(screen.queryByText(investmentLabel)).toBeNull();
});

it("refreshes stale reports together, retries network failure locally and separates the valuation basis", async () => {
  const { mount, state, change, rub, client, reads } = growthSetup();
  change.previous_reporting_month_id = 88;
  mount();
  const hero = within(await screen.findByRole("region", { name: "Главные показатели" }));
  await hero.findByText(/Данные отчётов не совпадают.*Обновить/);
  expect(hero.queryByRole("button", { name: "Повторить" })).toBeNull();
  const retry = screen.getByRole("button", { name: "Обновить" });
  await waitFor(() => expect(retry).toBeEnabled());
  expect(hero.queryByText(investmentLabel)).toBeNull();
  change.previous_reporting_month_id = 90;
  state.growthError = true;
  fireEvent.click(retry);
  await waitFor(() =>
    expect(client.getQueryState(queryKeys.closedReportComparison)?.status).toBe("error"),
  );
  const second = await hero.findByRole("button", { name: "Повторить" });
  state.growthError = false;
  const flow = change.flow_breakdown;
  if (!flow) throw new Error("Missing flow");
  flow.investment_valuation_difference = {
    amount: rub("0.01"),
    known_subtotal: rub("0.01"),
    items: [],
    reason_codes: [],
  };
  flow.unexplained = rub("-0.01");
  fireEvent.click(second);
  await breakdown();
  expect((await hero.findByText("Разница оценки")).nextElementSibling).toHaveTextContent("+0,01 ₽");
  expect(hero.getByText("Не объяснено", { selector: "dt" }).nextElementSibling).toHaveTextContent(
    "−0,01 ₽",
  );
  expect(hero.getByTestId("v2-capital-change")).toHaveTextContent("+40 000 ₽");
  expect(reads.filter((read) => read === fullRead)).toHaveLength(3);
  expect(reads.filter((read) => read === `${fullRead}?include_capital_change=false`)).toHaveLength(
    2,
  );
});

it("names affected accounts beside the known subtotal and comparison", async () => {
  const { mount, state } = setup();
  const currentPartial = {
    status: "partial" as const,
    reason_codes: ["active_account_snapshot_missing"],
    missing_account_ids: [2],
  };
  if (!state.comparison.current || !state.comparison.previous)
    throw new Error("Missing comparison fixtures");
  state.comparison.current.portfolio_source_coverage = currentPartial;
  state.comparison.previous.portfolio_source_coverage = {
    ...currentPartial,
    missing_account_ids: [3],
  };
  // The combined API coverage has no IDs, but each endpoint does.
  state.comparison.liquid_capital_net_delta_coverage = {
    ...currentPartial,
    missing_account_ids: [],
  };
  mount();
  expect(await screen.findByTestId("v2-capital")).toHaveTextContent("2 803 900 ₽");
  const hero = screen.getByRole("region", { name: "Главные показатели" });

  await waitFor(() =>
    expect(within(hero).getByTestId("portfolio-coverage-note")).toHaveTextContent(
      "Синтетический старый вклад",
    ),
  );
  fireEvent.click(within(hero).getByRole("button", { name: /Доход в месяц/ }));
  expect(within(hero).queryByTestId("portfolio-coverage-note")).toBeNull();
  const capital = within(hero).getByRole("button", { name: /Ликвидный капитал/ });
  expect(capital).toHaveTextContent("Частично");
  fireEvent.click(capital);
  const change = await breakdown();
  const note = change.getByTestId("portfolio-coverage-note");
  expect(note).toHaveTextContent("Синтетический брокерский счёт, Синтетический старый вклад");
  fireEvent.click(within(note).getByRole("button", { name: "Подробнее" }));
  expect(
    note.textContent?.match(/Синтетический брокерский счёт, Синтетический старый вклад/g),
  ).toHaveLength(2);
});

it("renders a backend pair once, with gross endpoints and a zero net delta", async () => {
  const { mount, state } = setup();
  const explanation = state.comparison.explanation;
  if (!explanation) throw new Error("Missing explanation");
  explanation.pairs = [
    {
      account_id: 7,
      account_name: "Synthetic funded account",
      previous: {
        debt_id: 5,
        debt_name: "Synthetic prior card",
        account_balance: { amount: "100.00", currency: "RUB" },
        debt_balance: { amount: "80.00", currency: "RUB" },
        net_contribution: { amount: "20.00", currency: "RUB" },
      },
      current: {
        debt_id: 6,
        debt_name: "Synthetic current card",
        account_balance: { amount: "40.00", currency: "RUB" },
        debt_balance: { amount: "20.00", currency: "RUB" },
        net_contribution: { amount: "20.00", currency: "RUB" },
      },
      net_contribution_delta: { amount: "0.00", currency: "RUB" },
    },
  ];
  explanation.noncomparable_account_ids = [8];
  explanation.residual_asset_class_deltas[0].amount.amount = "52660.00";
  explanation.residual_debt_contribution_delta.amount = "-10060.00";
  mount();
  await breakdown();
  const summary = await screen.findByText("Synthetic funded account");
  expect(screen.getAllByText("Synthetic funded account")).toHaveLength(1);
  expect(summary.closest("li")).toHaveTextContent("0 ₽");
  fireEvent.click(summary);
  expect(screen.getByText(/Synthetic prior card/)).toHaveTextContent("счёт 100 ₽");
  expect(screen.getByText(/Synthetic current card/)).toHaveTextContent("счёт 40 ₽");
  expect(screen.getByRole("button", { name: "Почему часть счетов не объединена" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Почему часть счетов не объединена" }));
  expect(screen.getByRole("tooltip")).toHaveTextContent("Для части счетов нет явной связи");
  expect(screen.queryByText(/Связь не устанавливает источник погашения/)).toBeNull();
});

it("distinguishes a positive deposit delta from negative deposits outside a linked pair", async () => {
  const { mount, state } = setup();
  const { explanation, asset_class_deltas: deltas } = state.comparison;
  if (!explanation || !deltas) throw new Error("Missing comparison");
  // Deposits +50 = linked +100 and remaining −50. The card fell by 40,
  // so the pair contributes +140. Only −50 + 140 enters the net change.
  state.comparison.asset_class_deltas = [{ asset_class: "deposits", amount: rub("50") }];
  state.comparison.liquid_capital_net_delta = rub("90");
  explanation.residual_asset_class_deltas = [{ asset_class: "deposits", amount: rub("-50") }];
  explanation.residual_debt_contribution_delta = rub("0");
  explanation.pairs = [
    {
      account_id: 1,
      account_name: "Связанный вклад",
      previous: {
        debt_id: 1,
        debt_name: "Карта",
        account_balance: rub("300"),
        debt_balance: rub("40"),
        net_contribution: rub("260"),
      },
      current: {
        debt_id: 2,
        debt_name: "Карта",
        account_balance: rub("400"),
        debt_balance: rub("0"),
        net_contribution: rub("400"),
      },
      net_contribution_delta: rub("140"),
    },
  ];
  mount();
  const panel = await breakdown();
  expect(panel.getByText("Депозиты до вычета долгов").nextElementSibling).toHaveTextContent(
    "+50 ₽",
  );
  expect(panel.getByText("Депозиты без связанных счетов").nextElementSibling).toHaveTextContent(
    "−50 ₽",
  );
  expect(panel.getByText("Связанный вклад").closest("li")).toHaveTextContent("+140 ₽");
  expect(panel.getAllByText("+140 ₽")).toHaveLength(1);
  expect(panel.getByText("Изменение ликвидного капитала").nextElementSibling).toHaveTextContent(
    "+90 ₽",
  );
});

it("withholds an unavailable or unreconciled explanation", async () => {
  const { mount, state } = setup();
  if (!state.comparison.explanation) throw new Error("Missing explanation");
  state.comparison.explanation.reconciles = false;
  mount();
  await breakdown();
  expect(await screen.findByText("Разложение изменения недоступно")).toBeVisible();
  expect(screen.queryByText("Вклад обязательств")).toBeNull();
});

it("hides cached pair facts during refetch and shows only the fresh readback", async () => {
  const { mount, client, state } = setup();
  mount();
  await breakdown();
  await screen.findByText("Вклад обязательств");
  act(() => {
    onlineManager.setOnline(false);
    void client.invalidateQueries({ queryKey: queryKeys.closedReportComparison });
  });
  await waitFor(() => expect(screen.queryByText("Вклад обязательств")).toBeNull());
  if (!state.comparison.explanation) throw new Error("Missing explanation");
  state.comparison.explanation.noncomparable_account_ids = [77];
  await act(async () => onlineManager.setOnline(true));
  await breakdown();
  expect(
    await screen.findByRole("button", { name: "Почему часть счетов не объединена" }),
  ).toBeVisible();
});

it("rejects a comparison whose previous CLOSED endpoint is stale", async () => {
  const { mount, state } = setup();
  if (!state.comparison.previous) throw new Error("Missing previous endpoint");
  state.comparison.previous.reporting_month_id = 89;
  mount();
  await screen.findByRole("heading", { name: "Обзор" });
  await waitFor(() => expect(screen.getByTestId("v2-capital-history")).toBeVisible());
  expect(screen.queryByText("Вклад обязательств")).toBeNull();
  expect(screen.queryByTestId("v2-capital-change")).toBeNull();
});

it("ignores a late old comparison after a corrected readback has settled", async () => {
  const { mount, client, state, reads } = setup();
  mount();
  await breakdown();
  await screen.findByText("Вклад обязательств");
  let release!: () => void;
  state.comparisonWait = new Promise<void>((resolve) => {
    release = resolve;
  });
  const priorReads = reads.length;
  act(() => {
    void client.invalidateQueries({ queryKey: queryKeys.closedReportComparison });
  });
  await waitFor(() => expect(reads.length).toBeGreaterThan(priorReads));
  await waitFor(() => expect(screen.queryByText("Вклад обязательств")).toBeNull());
  if (!state.comparison.explanation) throw new Error("Missing explanation");
  state.comparison.explanation.noncomparable_account_ids = [77];
  state.comparisonWait = null;
  await act(async () => {
    await client.invalidateQueries({ queryKey: queryKeys.closedReportComparison });
  });
  await breakdown();
  expect(
    await screen.findByRole("button", { name: "Почему часть счетов не объединена" }),
  ).toBeVisible();
  await act(async () => {
    release();
  });
  expect(screen.getByRole("button", { name: "Почему часть счетов не объединена" })).toBeVisible();
  expect(client.getQueryData(queryKeys.closedReportComparisonBasic)).toEqual(state.comparison);
});

it("links the newest closed snapshot without starting a sidebar step check", async () => {
  const { mount, state, reads } = setup();
  state.months = [
    uiV2Months[2],
    uiV2Months[0],
    { ...uiV2Months[1], month: 6, snapshot_date: "2031-06-30" },
  ];
  mount();
  expect(
    await screen.findByRole("link", { name: /Рабочий месяц: .*31\.07\.2031/ }),
  ).toHaveAttribute("href", "/v2/close?month=91");
  expect(reads).not.toContain("GET /api/months/working-status");
});

it("checks working status when a stale calendar only knows about closed reports", async () => {
  const { mount, client, reads } = setup();
  client.setQueryData(queryKeys.months, [uiV2Months[0]], { updatedAt: 1 });
  mount();
  expect(
    await screen.findByRole("link", { name: /Рабочий месяц: .*4 из 9 шагов/ }),
  ).toHaveAttribute("href", "/v2/close?month=12");
  expect(reads).toContain("GET /api/months/working-status");
});

it("keeps a newer draft separate and routes its single CTA to the server recommendation", async () => {
  const { mount, reads } = setup();
  mount();
  expect(await screen.findByTestId("v2-draft-action")).toHaveAttribute(
    "href",
    "/v2/close?month=12&step=market_quotes",
  );
  expect(screen.getByTestId("v2-draft-action")).toHaveAccessibleName(
    /Рабочий месяц: Август.2031, 4 из 9 шагов. Продолжить/,
  );
  expect(reads).toContain("GET /api/months/working-status");
  expect(screen.getByTestId("v2-capital")).toHaveTextContent("2 803 900 ₽");
  // The Month checklist is a Month page read; Home keeps the lighter workflow read.
  const workflowUrls = vi
    .mocked(fetch)
    .mock.calls.map(([input]) => String(input))
    .filter((url) => url.includes("/close-workflow"));
  expect(workflowUrls.length).toBeGreaterThan(0);
  expect(workflowUrls.some((url) => url.includes("include_checklist"))).toBe(false);
});

it("shows no financial snapshot when there is no closed report yet", async () => {
  const { mount, state, reads } = setup();
  state.months = [uiV2Months[1]];
  mount();
  expect(await screen.findByRole("heading", { name: "Закрой первый отчёт" })).toBeVisible();
  expect(screen.getByRole("link", { name: "Закрой первый месяц →" })).toHaveAttribute(
    "href",
    "/v2/close",
  );
  expect(screen.queryByTestId("v2-capital")).toBeNull();
  expect(reads.some((read) => read.includes("/api/analytics/"))).toBe(false);
  expect(await screen.findByTestId("v2-draft-action")).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "UI v1: предыдущий интерфейс →" }),
  ).not.toBeInTheDocument();
});

it("distinguishes an unavailable previous CLOSED base from a genuine zero", async () => {
  const { mount, state } = setup();
  state.months = [uiV2Months[0], uiV2Months[1]];
  state.comparison = makeUiV2Comparison({ firstClosed: true, zero: true });
  state.capital = makeUiV2CapitalHistory({ firstClosed: true, zero: true });
  state.income.points = state.income.points.slice(-1);
  state.income.points[0].passive_actual = rub("0");
  Object.assign(state.income.windows.rolling_12, {
    months_observed: 1,
    passive_months: 1,
    passive_monthly_average: rub("0"),
  });
  state.goals = makeUiV2Goals({ firstClosed: true, zero: true });
  mount();
  expect(await screen.findByTestId("v2-capital")).toHaveTextContent("0 ₽");
  expect(screen.getByText("Пока нет базы сравнения")).toBeVisible();
  expect(screen.queryByTestId("v2-capital-change")).toBeNull();
  expect(screen.getByTestId("v2-passive-actual")).toHaveTextContent("0 ₽");
  fireEvent.click(screen.getByRole("button", { name: /Пассивный доход/ }));
  expect(screen.getByTestId("v2-passive-history")).toHaveAttribute("data-point-count", "1");
  expect(screen.getByTestId("v2-passive-average")).toHaveTextContent("0 ₽");
  fireEvent.click(screen.getByRole("button", { name: "Период среднего дохода" }));
  expect(screen.getByRole("tooltip")).toHaveTextContent("Закрытых отчётов — 1");
  const goals = screen.getByRole("heading", { name: "Цели" }).closest("section");
  if (!goals) throw new Error("Goals panel is missing");
  expect(within(goals).getAllByText("0,0%").length).toBeGreaterThan(0);
  expect(within(goals).getByText("Резервный капитал")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /Ликвидный капитал/ }));
  expect(screen.getByText("Нужны два закрытых отчёта для сравнения")).toBeVisible();
});

it("uses the last 3/12 calendar months or all records without replacing gaps", async () => {
  const { mount } = setup();
  mount();
  expect(await screen.findByTestId("v2-capital-history")).toHaveAttribute("data-gap-count", "2");
  expect(screen.getByTestId("v2-capital-history")).toHaveAttribute("data-point-count", "4");
  fireEvent.click(screen.getByRole("button", { name: "3 месяца" }));
  expect(screen.getByRole("button", { name: "12 месяцев" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Всё время" })).toBeInTheDocument();
  expect(screen.getByTestId("v2-capital-history")).toHaveAttribute("data-point-count", "2");
  expect(screen.getByTestId("v2-capital-history")).toHaveAttribute("data-gap-count", "1");
  expect(
    screen.queryByText(/Пропуски показаны разрывами; значения не интерполируются/i),
  ).toBeNull();
});

it("keeps liabilities and negative net visible when every asset slice is zero", async () => {
  const { mount, state } = setup();
  if (!state.comparison.current) throw new Error("Synthetic comparison has no current report");
  for (const item of state.comparison.current.allocation) item.amount.amount = "0.00";
  state.comparison.current.liquid_assets_total = { amount: "0.00", currency: "RUB" };
  state.comparison.current.included_debts.amount = "400000.00";
  state.comparison.current.liquid_capital_net = { amount: "-400000.00", currency: "RUB" };
  mount();
  const detail = await breakdown();
  expect(screen.getByTestId("v2-capital")).toHaveTextContent("−400 000 ₽");
  expect(detail.getByText("Обязательства").nextElementSibling).toHaveTextContent("400 000 ₽");
});

it("does not turn missing passive history into a measured zero", async () => {
  const { mount, state } = setup();
  for (const point of state.income.points) point.passive_actual = null;
  Object.assign(state.income.windows.rolling_12, {
    passive_months: 0,
    passive_monthly_average: null,
    monthly_average: null,
    passive_share_pct: null,
  });
  mount();
  expect(await screen.findByTestId("v2-passive-actual")).toHaveTextContent("—");
  expect(screen.queryByTestId("v2-passive-average")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Пассивный доход/ }));
  expect(screen.getByText("За этот период нет данных")).toBeVisible();
});

it("uses the actual passive coverage, preserves a known zero and switches just one plot", async () => {
  const { mount, state } = setup();
  state.income.points[1].passive_actual = null;
  state.income.points[2].passive_actual = rub("0");
  Object.assign(state.income.windows.rolling_12, {
    passive_months: 2,
    passive_monthly_average: rub("10000"),
  });
  state.income.configured_start_month = "2031-05";
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Пассивный доход/ }));
  expect(await screen.findByTestId("v2-passive-history")).toHaveAttribute("data-point-count", "2");
  expect(screen.queryByTestId("v2-capital-history")).toBeNull();
  expect(screen.getByTestId("v2-passive-average")).toHaveTextContent("10 000 ₽");
  fireEvent.click(screen.getByRole("button", { name: "Период среднего дохода" }));
  expect(screen.getByRole("tooltip")).toHaveTextContent(
    "с пассивным доходом — 2 · учёт с мая 2031",
  );
});

it("does not substitute an estimate for missing cash earnings or erase paid bonuses", async () => {
  const { mount, state } = setup();
  Object.assign(state.income.points[3], {
    salary_actual: null,
    salary_net: rub("123456"),
    salary_is_estimate: true,
    total_actual: null,
    bonus_net: rub("5000"),
    passive_actual: rub("0"),
  });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Доход в месяц/ }));
  const chart = within(await screen.findByTestId("v2-income-history"));
  fireEvent.click(chart.getByRole("button", { name: /Июль/ }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText(/Премия/)).toHaveTextContent("5 000 ₽");
  expect(dialog.getByText(/Пассивный/)).toHaveTextContent("0 ₽");
  expect(dialog.getByText(/Зарплата/)).toHaveTextContent("нет данных");
  expect(dialog.queryByText(/123.456/)).toBeNull();
  fireEvent.click(dialog.getByText("Закрыть"));
  fireEvent.click(screen.getByRole("button", { name: /Доходы Данные неполные/ }));
  expect(screen.getByRole("dialog")).toHaveTextContent("Нет полного итога");
  expect(screen.getByRole("dialog")).toHaveTextContent("5 000 ₽");
});

it("uses only comparable months and suppresses the percentage for unrelated accounts", async () => {
  const { mount, state } = setup();
  Object.assign(state.spending.comparison.months[0], { same_accounts: false });
  mount();
  const spending = await screen.findByRole("link", { name: /Расходы Несопоставимые источники/ });
  expect(spending).toHaveTextContent("52 000 ₽");
  expect(spending).not.toHaveTextContent("%");
});

it.each([null, "29900.00"])(
  "hides spending change %s when the visible average is zero",
  async (delta) => {
    const { mount, state } = setup();
    const sample = state.spending.comparison;
    Object.assign(state.spending, { total: rub("1"), known_subtotal: rub("1") });
    Object.assign(sample, {
      average_total: rub("0.00"),
      delta_percent: delta,
      months: ["2031-04", "2031-05", "2031-06"].map((month) => ({ ...sample.months[0], month })),
    });
    mount();
    const spending = await screen.findByRole("link", { name: /Расходы Нет базы для %/ });
    expect(spending).toHaveTextContent("за 3 мес.");
    expect(spending).toHaveTextContent("1 ₽");
    expect(spending).not.toHaveTextContent(/29\s?900/);
  },
);

it("keeps a partial spending month out of the comparison", async () => {
  const { mount, state } = setup();
  Object.assign(state.spending, { total: null, processing_count: 1 });
  mount();
  const spending = await screen.findByRole("link", { name: /Расходы Известная часть/ });
  expect(spending).toHaveTextContent("52 000 ₽");
  expect(spending).not.toHaveTextContent("%");
});

it("keeps other Home blocks usable when one financial widget fails", async () => {
  const { mount, state } = setup();
  state.passiveError = true;
  mount();
  expect(await screen.findByTestId("v2-capital")).toBeVisible();
  expect(screen.getByTestId("v2-capital-history")).toBeVisible();
  expect(screen.queryByTestId("v2-passive-actual")).toBeNull();
  expect(screen.getByRole("button", { name: /Пассивный доход/ })).toBeVisible();
  expect(screen.getAllByText("Доходы временно недоступны").length).toBeGreaterThan(0);
});

it("fails only the mismatched read model closed instead of relabelling another report", async () => {
  const { mount, state } = setup();
  if (!state.comparison.current) throw new Error("Synthetic comparison has no current report");
  state.comparison.current.reporting_month_id = 999;
  mount();
  expect(await screen.findByTestId("v2-passive-actual")).toBeVisible();
  expect(screen.queryByTestId("v2-capital")).toBeNull();
  expect(screen.queryByTestId("v2-capital-change")).toBeNull();
});

it("hides cached widget values while offline revalidation is paused", async () => {
  const { mount, client, reads } = setup();
  mount();
  await screen.findByTestId("v2-passive-actual");
  const readCount = reads.length;
  act(() => {
    onlineManager.setOnline(false);
    void client.invalidateQueries({ queryKey: queryKeys.totalIncome(91) });
  });
  await waitFor(() => expect(screen.queryByTestId("v2-passive-actual")).toBeNull());
  expect(screen.getByTestId("v2-capital")).toBeVisible();
  expect(reads).toHaveLength(readCount);
  await act(async () => onlineManager.setOnline(true));
  expect(await screen.findByTestId("v2-passive-actual")).toBeVisible();
});

it("waits for delayed goals and income without reporting an error or incomplete cash data", async () => {
  const { mount, state } = setup();
  let finish = () => {};
  state.goalsWait = new Promise<void>((resolve) => {
    finish = resolve;
  });
  state.incomeWait = state.goalsWait;
  mount();
  const panel = within(await screen.findByRole("region", { name: "Цели" }));
  expect(panel.getByRole("status")).toHaveTextContent("Загружаем цели…");
  expect(panel.queryByRole("alert")).toBeNull();
  expect(panel.queryByRole("button", { name: "Повторить" })).toBeNull();
  const income = screen.getByRole("button", { name: /Доходы Загружаем/ });
  fireEvent.click(income);
  const detail = within(screen.getByRole("dialog"));
  expect(detail.getByRole("status")).toHaveTextContent("Загружаем доходы…");
  expect(detail.queryByText("Нет полного итога")).toBeNull();
  await act(async () => finish());
  expect(await panel.findByText("Резервный капитал")).toBeVisible();
  expect(income).toHaveTextContent("Зарплата, премии и выплаты");
  expect(await detail.findByText("120 000 ₽")).toBeVisible();
});

it("hides cached goals until verified and distinguishes a failed refresh from an empty retry", async () => {
  const { mount, client, state } = setup();
  mount();
  const panel = within(await screen.findByRole("region", { name: "Цели" }));
  expect(await panel.findByText("Резервный капитал")).toBeVisible();
  let finish = () => {};
  state.goalsWait = new Promise<void>((resolve) => {
    finish = resolve;
  });
  state.goalsError = true;
  act(() => {
    void client.invalidateQueries({ queryKey: queryKeys.goalSummary(91) });
  });
  expect(await panel.findByText("Загружаем цели…")).toBeVisible();
  expect(panel.queryByText("Резервный капитал")).toBeNull();
  expect(panel.queryByRole("button", { name: "Повторить" })).toBeNull();
  await act(async () => finish());
  expect(await panel.findByRole("alert")).toHaveTextContent("Данные временно недоступны");
  expect(panel.queryByText("Резервный капитал")).toBeNull();
  state.goalsError = false;
  state.goals = [];
  fireEvent.click(panel.getByRole("button", { name: "Повторить" }));
  expect(await panel.findByText("Для активных целей пока нет оценки.")).toBeVisible();
  expect(panel.queryByRole("alert")).toBeNull();
  expect(panel.queryByRole("button", { name: "Повторить" })).toBeNull();
});

it("renders only active goals with backend-supported progress and no invented ETA", async () => {
  const { mount, state } = setup();
  state.goals.push({
    ...state.goals[0],
    id: 99,
    name: "Неподдерживаемая цель",
    achievement_forecast: {
      ...state.goals[0].achievement_forecast,
      goal_id: 99,
      current_value: null,
      progress_pct: null,
      status: "unsupported",
    },
  });
  mount();
  expect(await screen.findByText("Резервный капитал")).toBeVisible();
  expect(screen.getByRole("link", { name: /Пассивный доход/ })).toBeVisible();
  expect(screen.queryByText("Неподдерживаемая цель")).toBeNull();
  expect(screen.queryByText(/достигн|ETA|прогноз.*дата/i)).toBeNull();
});

it("fails the whole goals widget closed on goal identity or version mismatch", async () => {
  const { mount, state } = setup();
  state.goals[0].achievement_forecast.goal_id = 999;
  (state.goals[1].achievement_forecast as { method_version: string }).method_version =
    "goal_achievement_v2";
  mount();
  await screen.findByTestId("v2-capital");
  const title = screen.getByRole("heading", { name: "Цели" });
  const panel = title.closest("section");
  if (!panel) throw new Error("Goals panel is missing");
  expect(within(panel).getByText("Данные временно недоступны")).toBeVisible();
  expect(within(panel).queryByText("Резервный капитал")).toBeNull();
  expect(within(panel).queryByText("Пассивный доход")).toBeNull();
});

it("fails the goals widget closed on forecast-sourced progress provenance", async () => {
  const { mount, state } = setup();
  state.goals[0].achievement_forecast.source_forecast_version = "forecast_v2";
  mount();
  await screen.findByTestId("v2-capital");
  const title = screen.getByRole("heading", { name: "Цели" });
  const panel = title.closest("section");
  if (!panel) throw new Error("Goals panel is missing");
  expect(within(panel).getByText("Данные временно недоступны")).toBeVisible();
  expect(within(panel).queryByText("Резервный капитал")).toBeNull();
});

it("keeps latest closed facts and the URL without rendering a legacy escape", async () => {
  const { mount } = setup("/v2?month=12&step=actual_payouts");
  mount();
  expect(await screen.findByTestId("v2-capital")).toHaveTextContent("2 803 900 ₽");
  expect(
    screen.queryByRole("link", { name: "Открыть этот раздел в предыдущем интерфейсе →" }),
  ).not.toBeInTheDocument();
  expect(screen.getByTestId("test-location")).toHaveTextContent("/v2?month=12&step=actual_payouts");
});

it.each(["/v2?month=012&step=actual_payouts", "/v2?month=12&month=91&step=actual_payouts"])(
  "renders no legacy escape for malformed or duplicate context: %s",
  async (path) => {
    const { mount } = setup(path);
    mount();
    await screen.findByTestId("v2-capital");
    expect(
      screen.queryByRole("link", { name: "Открыть этот раздел в предыдущем интерфейсе →" }),
    ).not.toBeInTheDocument();
  },
);

it("renders no legacy escape for duplicate step context", async () => {
  const { mount } = setup("/v2?month=12&step=actual_payouts&step=review");
  mount();
  await screen.findByTestId("v2-capital");
  expect(
    screen.queryByRole("link", { name: "Открыть этот раздел в предыдущем интерфейсе →" }),
  ).not.toBeInTheDocument();
});

it("recovers the root report list without querying a guessed report", async () => {
  const { mount, state, reads } = setup();
  state.monthsError = true;
  mount();
  expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось загрузить");
  expect(reads).toContain("GET /api/months/working-status");
  expect(reads.some((read) => read.includes("/api/analytics/"))).toBe(false);
  state.monthsError = false;
  fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
  expect(await screen.findByTestId("v2-capital")).toBeVisible();
});

it("links the report-context line to the contextual archive", async () => {
  const { mount } = setup();
  mount();

  await screen.findByTestId("v2-capital");
  expect(screen.getByRole("link", { name: "Все месяцы →" })).toHaveAttribute("href", "/v2/reports");
});

describe("UI v2 isolation", () => {
  it("keeps navigation and a content skeleton in the initial lazy-loading fallback", () => {
    const pending = new Promise<never>(() => undefined);
    function Pending(): never {
      throw pending;
    }

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter>
          <Suspense fallback={<UiV2LoadingFallback />}>
            <Pending />
          </Suspense>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByRole("status", { name: "Загружаем раздел…" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    expect(screen.getByRole("navigation", { name: "Основная навигация" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Обзор" })).toHaveAttribute("href", "/v2");
  });

  it("offers a reload when the lazy Home crashes", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    function Broken(): never {
      throw new Error("synthetic component failure");
    }
    render(
      <MemoryRouter>
        <UiV2ErrorBoundary>
          <Broken />
        </UiV2ErrorBoundary>
      </MemoryRouter>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Основной интерфейс не загрузился");
    expect(screen.getByRole("button", { name: "Повторить загрузку" })).toBeVisible();
    expect(screen.queryByRole("link", { name: /UI v1/ })).not.toBeInTheDocument();
  });
});

it("shows the configured April boundary in genitive only on disclosure", async () => {
  const { mount, state } = setup();
  state.income.configured_start_month = "2031-04";
  mount();

  await screen.findByTestId("v2-passive-actual");
  expect(screen.queryByRole("tooltip")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Пассивный доход/ }));
  fireEvent.click(screen.getAllByRole("button", { name: "Период среднего дохода" })[0]);
  expect(screen.getByRole("tooltip")).toHaveTextContent("учёт с апреля 2031");
});

it("shows unknown capital totals as a dash, not zero, when the closed month has no snapshots", async () => {
  const { mount, state } = setup();
  if (!state.comparison.current) throw new Error("Synthetic comparison has no current report");
  state.comparison.current.portfolio_source_coverage = {
    status: "unavailable",
    reason_codes: [],
    missing_account_ids: [],
  };
  state.comparison.current.liquid_assets_total = { amount: "0.00", currency: "RUB" };
  state.comparison.current.included_debts.amount = "0.00";
  state.comparison.current.liquid_capital_net = { amount: "0.00", currency: "RUB" };
  for (const item of state.comparison.current.allocation) item.amount.amount = "0.00";
  mount();
  expect(await screen.findByTestId("v2-capital")).toHaveTextContent("—");
  const hero = screen.getByRole("region", { name: "Главные показатели" });
  expect(within(hero).getByText("Нет снимков капитала")).toBeVisible();
  const details = await breakdown();
  expect(details.getByText("Активы").nextElementSibling).toHaveTextContent(/^—$/);
  expect(details.getByText("Обязательства").nextElementSibling).toHaveTextContent(/^—$/);
});

it("never shows 100 % for a capital goal that is not reached", async () => {
  const { mount, state } = setup();
  const capitalGoal = state.goals.find((goal) => goal.goal_type === "capital");
  if (!capitalGoal) throw new Error("Synthetic capital goal is missing");
  capitalGoal.achievement_forecast.progress_pct = "99.50";
  capitalGoal.achievement_forecast.remaining_amount = { amount: "25000.00", currency: "RUB" };
  mount();
  await screen.findByTestId("v2-capital");
  const hero = screen.getByRole("region", { name: "Главные показатели" });
  expect(within(hero).queryByText(/До цели/)).toBeNull();
  expect(screen.getByRole("link", { name: /Резервный капитал/ })).toHaveTextContent("99,5%");
});
