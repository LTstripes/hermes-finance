import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createQueryClient } from "../queryClient";
import { salaryFixture } from "../test/monthSalaryTaxFixtures";
import {
  makeUiV2CapitalHistory,
  makeUiV2Cash,
  makeUiV2Deposits,
  makeUiV2LongHistory,
  makeUiV2Positions,
  makeUiV2RiskAllocation,
  uiV2Accounts,
  uiV2CapitalMonthId,
  uiV2CapitalPreviousMonthId,
  uiV2Instruments,
  uiV2LongHistoryFirstMonthId,
  uiV2Months,
} from "../test/uiV2Fixtures";
import UiV2ReportPage from "./UiV2ReportPage";

const historicalId = uiV2CapitalPreviousMonthId;

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="test-location">{`${location.pathname}${location.search}`}</output>;
}

function setup(
  path = `/v2/reports/${historicalId}`,
  { monthId = historicalId }: { monthId?: number } = {},
) {
  const client = createQueryClient();
  const reads: string[] = [];
  const state = {
    salary: salaryFixture(monthId),
    months: uiV2Months,
    composition: makeUiV2CapitalHistory(),
    risk: makeUiV2RiskAllocation({ monthId }),
    cash: makeUiV2Cash({ monthId }),
    deposits: makeUiV2Deposits({ monthId }),
    positions: makeUiV2Positions({ monthId }),
    accounts: uiV2Accounts,
    instruments: uiV2Instruments,
    monthsError: false,
    compositionError: false,
    riskError: false,
    cashError: false,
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
      switch (url.pathname) {
        case `/api/months/${monthId}/summary`:
          expect(url.searchParams.get("include_capital_change")).toBe("false");
          data = state.salary.summary;
          break;
        case "/api/incomes":
          expect(url.searchParams.get("month_id")).toBe(String(monthId));
          data = [state.salary.salary];
          break;
        case "/api/months":
          data = state.months;
          failed = state.monthsError;
          break;
        case "/api/analytics/capital-composition":
          data = state.composition;
          failed = state.compositionError;
          break;
        case "/api/analytics/risk-allocation":
          expect(url.searchParams.get("month_id")).toBe(String(monthId));
          expect(url.searchParams.get("top_n")).toBe("5");
          data = state.risk;
          failed = state.riskError;
          break;
        case "/api/cash-balances":
          expect(url.searchParams.get("month_id")).toBe(String(monthId));
          data = state.cash;
          failed = state.cashError;
          break;
        case "/api/deposits":
          expect(url.searchParams.get("month_id")).toBe(String(monthId));
          data = state.deposits;
          break;
        case "/api/positions":
          expect(url.searchParams.get("month_id")).toBe(String(monthId));
          data = state.positions;
          break;
        case "/api/accounts":
          data = state.accounts;
          break;
        case "/api/instruments":
          data = state.instruments;
          break;
        default:
          throw new Error(`Unexpected API: ${url.pathname}${url.search}`);
      }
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
            <Route path="v2/reports/:monthId" element={<UiV2ReportPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }
  return { client, mount, reads, state };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("UI v2 historical report", () => {
  it("shows salary tax for the selected closed report from read-only APIs", async () => {
    const { mount, state } = setup();
    state.salary.summary.salary_actual_net = { amount: "87500.00", currency: "RUB" };
    mount();
    const salary = await screen.findByRole("region", { name: "Налог на зарплату" });
    expect(salary).toHaveTextContent("До налога 100 000 ₽");
    expect(salary).toHaveTextContent("Расчётный налог (13% + 15%) 14 000,01 ₽");
    expect(salary).toHaveTextContent("На руки 87 500 ₽");
    expect(within(salary).getAllByText(/Выплата отличается/)).toHaveLength(1);
  });
  it("marks the selected historical known subtotal when its source coverage is partial", async () => {
    const { mount, state } = setup();
    const selected = state.composition.points.find(
      (point) => point.reporting_month_id === historicalId,
    );
    if (!selected) throw new Error("Missing historical point fixture");
    selected.portfolio_source_coverage = {
      status: "partial",
      reason_codes: ["active_account_snapshot_missing"],
      missing_account_ids: [2],
    };
    mount();
    expect(await screen.findByTestId("report-net")).toHaveTextContent("2 761 300 ₽");
    await waitFor(() =>
      expect(screen.getByTestId("portfolio-coverage-note")).toHaveTextContent(
        "Частично: нет снимка счёта: Синтетический старый вклад",
      ),
    );
  });

  it("shows the historical context, canonical values, composition and neighbours", async () => {
    const { mount, reads } = setup();
    const view = mount();

    expect(
      await screen.findByRole("heading", { level: 1, name: "Исторический отчёт" }),
    ).toBeVisible();
    await screen.findByTestId("report-net");
    const context = screen.getByTestId("v2-report-context");
    expect(context).toHaveAttribute("data-context", "historical");
    expect(context).toHaveTextContent("Исторический отчёт");
    expect(context).toHaveTextContent("Закрыт");
    expect(context).toHaveTextContent("Май 2031");
    expect(context).toHaveTextContent("Снимок 31.05.2031");
    expect(context).toHaveTextContent("Источник: Вручную");
    expect(
      within(context).getByRole("link", { name: /^Последний закрытый месяц: Июль/ }),
    ).toHaveAttribute("href", "/v2");
    expect(within(context).getByRole("link", { name: "Портфель" })).toHaveAttribute(
      "href",
      "/v2/capital",
    );

    expect(screen.getByTestId("report-net")).toHaveTextContent("2 761 300 ₽");
    expect(screen.getByTestId("report-assets")).toHaveTextContent("3 151 300 ₽");
    expect(screen.getByTestId("report-debts")).toHaveTextContent("−390 000 ₽");

    const composition = screen.getByTestId("report-composition");
    expect(within(composition).getAllByRole("listitem")).toHaveLength(5);
    expect(screen.getByTestId("report-class-cash")).toHaveTextContent("751 300 ₽");
    expect(screen.getByTestId("report-class-gold_other")).toHaveTextContent("Золото");
    const compositionPanel = screen.getByTestId("report-panel-report-composition-title");
    fireEvent.click(within(compositionPanel).getByRole("button", { name: "Доли" }));
    expect(screen.getByTestId("report-class-cash")).toHaveTextContent("%");
    expect(screen.queryByTestId("report-composition-empty")).toBeNull();

    await screen.findByTestId("report-history");
    expect(screen.getByTestId("report-history")).toHaveAttribute("data-point-count", "3");
    expect(screen.getByTestId("report-history")).toHaveAttribute(
      "data-window-last-id",
      String(historicalId),
    );
    expect(view.container.querySelector('[data-highlight-key="2031-05"]')).not.toBeNull();
    expect(screen.queryByText(/Пропуски остаются пропусками/)).toBeNull();
    expect(screen.getByTestId("report-neighbour-previous")).toHaveAttribute(
      "href",
      "/v2/reports/89",
    );
    expect(screen.getByTestId("report-neighbour-next")).toHaveAttribute("href", "/v2/reports/91");

    expect(
      screen.getByText(/Поздние цены, остатки и позиции никогда не подставляются/),
    ).toBeVisible();

    expect(reads.every((read) => read.startsWith("GET "))).toBe(true);
    expect(reads.map((read) => read.split(" ")[1]).sort()).toEqual([
      "/api/accounts",
      "/api/analytics/capital-composition",
      "/api/analytics/risk-allocation?month_id=90&top_n=5&forecast_version=v1",
      "/api/cash-balances?month_id=90",
      "/api/deposits?month_id=90",
      "/api/incomes?month_id=90",
      "/api/instruments",
      "/api/months",
      "/api/months/90/summary?include_capital_change=false",
      "/api/positions?month_id=90",
    ]);
  });

  it("omits empty holding sections after successful reads while preserving populated sections", async () => {
    const { mount, state } = setup();
    state.cash = [];
    state.deposits = [];
    mount();
    await screen.findByTestId("report-holding-position-501");
    expect(screen.queryByRole("heading", { name: "Денежные строки" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Вклады" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Позиции" })).toBeVisible();
  });

  it("never shows a historical delta or historical performance", async () => {
    const { mount, reads } = setup();
    mount();

    await screen.findByTestId("report-net");
    expect(screen.queryByRole("heading", { name: "Где изменились суммы" })).toBeNull();
    expect(screen.queryByText(/XIRR/)).toBeNull();
    expect(screen.queryByText(/TWRR/)).toBeNull();
    expect(reads.some((read) => read.includes("/api/performance/"))).toBe(false);
    expect(
      within(screen.getByTestId("v2-report-context")).getByRole("link", { name: "Обзор" }),
    ).toHaveAttribute("href", "/v2");
    expect(
      within(screen.getByTestId("v2-report-context")).getByRole("link", { name: "Портфель" }),
    ).toHaveAttribute("href", "/v2/capital");
  });

  it("shows the report rows of that month with the excluded-row label", async () => {
    const { mount } = setup();
    mount();

    expect(await screen.findByTestId("report-holding-deposit-601")).toHaveTextContent(
      "Синтетический вклад",
    );
    expect(screen.getByTestId("report-holding-deposit-601")).toHaveAttribute(
      "data-included",
      "true",
    );
    const excluded = screen.getByTestId("report-holding-cash-702");
    expect(excluded).toHaveAttribute("data-included", "false");
    expect(within(excluded).getByText("не входит в ликвидный капитал")).toBeVisible();
    expect(screen.getByTestId("report-holding-position-501")).toHaveTextContent(
      "Синтетическая акция",
    );
    expect(
      screen.queryByText(/Итоги берутся из подтверждённой сводки, а не из суммы строк/),
    ).toBeNull();
    expect(screen.getByTestId("report-top-positions")).toBeVisible();
    expect(screen.getByTestId("report-top-positions")).toHaveTextContent("Синтетическая облигация");
  });

  it("hides the linked-pair block when there are no pairs and shows only the aggregate otherwise", async () => {
    const { mount } = setup();
    mount();

    await screen.findByTestId("report-net");
    expect(screen.queryByTestId("report-linked-pairs")).toBeNull();

    cleanup();
    const second = setup();
    const may = second.state.composition.points.find(
      (point) => point.reporting_month_id === historicalId,
    );
    if (!may) throw new Error("Synthetic May point is missing");
    may.linked_pair_assets.amount = "1400000.00";
    may.linked_pair_debts.amount = "400000.00";
    may.linked_pair_net_contribution.amount = "1000000.00";
    second.mount();

    const pairs = await screen.findByTestId("report-linked-pairs");
    expect(pairs).toHaveTextContent("1 400 000 ₽");
    expect(pairs).toHaveTextContent("400 000 ₽");
    expect(pairs).toHaveTextContent("1 000 000 ₽");
    // Aggregate context only: no per-pair detail and no second subtraction.
    expect(pairs.querySelectorAll("li")).toHaveLength(3);
    expect(
      screen.queryByText(/уже входят в ликвидные активы и включённые обязательства/),
    ).toBeNull();
  });

  it("links the historical report to native data and performance workspaces", async () => {
    const { mount } = setup();
    mount();

    const handoff = await screen.findByTestId("report-workspace-links");
    expect(
      within(handoff).getByRole("link", { name: "Данные отчётного месяца →" }),
    ).toHaveAttribute("href", `/v2/close?month=${historicalId}`);
    expect(within(handoff).getByRole("link", { name: "Доходность →" })).toHaveAttribute(
      "href",
      "/v2/returns",
    );
    expect(within(handoff).getByRole("link", { name: "Отчётные месяцы →" })).toHaveAttribute(
      "href",
      "/v2/data/months",
    );
    expect(
      screen.queryByRole("link", { name: "Открыть этот раздел в предыдущем интерфейсе →" }),
    ).not.toBeInTheDocument();
    expect(
      within(screen.getByTestId("v2-report-context")).getByRole("link", { name: "Портфель" }),
    ).not.toHaveAttribute("aria-current");
  });

  it("moves focus to the report heading and stays reachable from the archive", async () => {
    const { mount } = setup();
    mount();

    const heading = await screen.findByRole("heading", { level: 1, name: "Исторический отчёт" });
    await waitFor(() => expect(document.activeElement).toBe(heading));
    expect(screen.getByRole("link", { name: "← Все отчёты" })).toHaveAttribute(
      "href",
      "/v2/reports",
    );
  });

  it("treats the draft deep link as a draft, not as history", async () => {
    const { mount, reads } = setup("/v2/reports/12");
    mount();

    expect(await screen.findByRole("heading", { name: "Этот месяц ещё не закрыт" })).toBeVisible();
    expect(screen.getByText(/черновик, не исторический отчёт/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Закрытие месяца →" })).toHaveAttribute(
      "href",
      "/v2/close?month=12&step=final_review_close",
    );
    expect(screen.queryByTestId("report-net")).toBeNull();
    expect(reads.some((read) => read.includes("/api/analytics/"))).toBe(false);
  });

  it("treats the latest closed deep link as the current report, not as history", async () => {
    const { mount, reads } = setup(`/v2/reports/${uiV2CapitalMonthId}`);
    mount();

    expect(await screen.findByRole("heading", { name: "Это текущий отчёт" })).toBeVisible();
    expect(screen.getByText(/последний закрытый отчёт/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Обзор →" })).toHaveAttribute("href", "/v2");
    expect(screen.getByRole("link", { name: "Все отчёты →" })).toHaveAttribute(
      "href",
      "/v2/reports",
    );
    expect(screen.queryByTestId("report-net")).toBeNull();
    expect(reads.some((read) => read.includes("/api/analytics/"))).toBe(false);
  });

  it("answers an unknown and a malformed id without inventing a report", async () => {
    const { mount, reads } = setup("/v2/reports/999");
    mount();
    expect(await screen.findByRole("heading", { name: "Отчёт не найден" })).toBeVisible();

    cleanup();
    const malformed = setup("/v2/reports/012");
    malformed.mount();
    expect(await screen.findByRole("heading", { name: "Отчёт не найден" })).toBeVisible();
    expect(malformed.reads.some((read) => read.includes("/api/analytics/"))).toBe(false);
    expect(reads.some((read) => read.includes("/api/analytics/"))).toBe(false);
  });

  it("fails the report closed when its own snapshot is not confirmed", async () => {
    const { mount, state } = setup();
    state.composition = {
      asset_classes: state.composition.asset_classes,
      points: state.composition.points.filter((point) => point.reporting_month_id !== historicalId),
    };
    mount();

    expect(await screen.findByRole("heading", { name: "Нет снимка отчёта" })).toBeVisible();
    expect(screen.queryByTestId("report-net")).toBeNull();
  });

  it("hides money and offers a retry when the composition series fails", async () => {
    const { mount, state } = setup();
    state.compositionError = true;
    mount();

    expect(await screen.findByRole("heading", { name: "Не удалось загрузить" })).toBeVisible();
    expect(screen.queryByTestId("report-net")).toBeNull();
    state.compositionError = false;
    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByTestId("report-net")).toHaveTextContent("2 761 300 ₽");
  });

  it("keeps unrelated blocks alive when one widget fails", async () => {
    const { mount, state } = setup();
    state.riskError = true;
    mount();

    expect(await screen.findByTestId("report-net")).toHaveTextContent("2 761 300 ₽");
    expect(screen.getByTestId("report-composition")).toBeVisible();
    expect(screen.getByTestId("report-holding-deposit-601")).toBeVisible();
    const positionsPanel = screen.getByRole("heading", { name: "Топ позиций" }).closest("section");
    if (!positionsPanel) throw new Error("Top-positions panel is missing");
    await waitFor(() =>
      expect(within(positionsPanel).getByText("Данные временно недоступны")).toBeVisible(),
    );
    expect(screen.queryByTestId("report-top-positions")).toBeNull();
  });

  it("fails the concentration closed when the risk read model is unsupported", async () => {
    const { mount, state } = setup();
    state.risk = makeUiV2RiskAllocation({ monthId: historicalId, unsupportedPositions: true });
    mount();

    expect(await screen.findByText(/оценка позиции непригодна для расчёта/i)).toBeVisible();
    expect(screen.queryByTestId("report-top-positions")).toBeNull();
    expect(screen.getByTestId("report-net")).toHaveTextContent("2 761 300 ₽");
  });

  it("fails only the failed row list closed and never re-sums rows into the totals", async () => {
    const { mount, state } = setup();
    state.cashError = true;
    mount();

    expect(await screen.findByTestId("report-net")).toHaveTextContent("2 761 300 ₽");
    expect(screen.queryByTestId("report-holding-cash-701")).toBeNull();
    expect(screen.getByTestId("report-holding-deposit-601")).toBeVisible();
    const cashSection = screen.getByRole("heading", { name: "Денежные строки" }).closest("div");
    if (!cashSection) throw new Error("Cash sub-block is missing");
    expect(within(cashSection).getByText("Данные временно недоступны")).toBeVisible();
  });

  it("shows a genuine zero report as zero without inventing shares", async () => {
    const { mount, state } = setup();
    const may = state.composition.points.find((point) => point.reporting_month_id === historicalId);
    if (!may) throw new Error("Synthetic May point is missing");
    may.liquid_assets_total = { amount: "0.00", currency: "RUB" };
    may.included_debts.amount = "0.00";
    may.liquid_capital_net = { amount: "0.00", currency: "RUB" };
    may.allocation = may.allocation.map((item) => ({
      ...item,
      amount: { ...item.amount, amount: "0.00" },
    }));
    mount();

    expect(await screen.findByTestId("report-net")).toHaveTextContent("0 ₽");
    expect(screen.getByTestId("report-class-cash")).toHaveTextContent("0 ₽");
    expect(screen.getByTestId("report-assets")).toHaveTextContent("0 ₽");
    expect(screen.getByTestId("report-debts")).toHaveTextContent("−0 ₽");
    expect(screen.queryByTestId("report-composition-empty")).toBeNull();
    fireEvent.click(
      within(screen.getByTestId("report-panel-report-composition-title")).getByRole("button", {
        name: "Доли",
      }),
    );
    expect(screen.getByTestId("report-class-cash")).toHaveTextContent("—");
  });

  it("keeps the history window anchored to the opened report", async () => {
    const { mount } = setup();
    mount();

    const history = await screen.findByTestId("report-history");
    // February + April end before the opened May report; the window must not slide
    // to the newest closed month.
    expect(history).toHaveAttribute("data-point-count", "3");
    expect(history).toHaveAttribute("data-window-first-id", "88");
    expect(history).toHaveAttribute("data-window-last-id", String(historicalId));
    expect(screen.queryByText(/окно заканчивается открытым отчётом/)).toBeNull();

    fireEvent.click(
      within(screen.getByTestId("report-panel-report-history-title")).getByRole("button", {
        name: "3 месяца",
      }),
    );
    expect(screen.getByTestId("report-history")).toHaveAttribute("data-point-count", "3");
    expect(screen.getByTestId("report-history")).toHaveAttribute(
      "data-window-last-id",
      String(historicalId),
    );

    fireEvent.click(
      within(screen.getByTestId("report-panel-report-history-title")).getByRole("button", {
        name: "Всё время",
      }),
    );
    expect(screen.getByTestId("report-history")).toHaveAttribute("data-point-count", "4");
    expect(screen.queryByText(/Показаны все закрытые отчёты \(4\)/)).toBeNull();
  });

  it("regression: an older report keeps its highlight when newer closed months exceed the window", async () => {
    const long = makeUiV2LongHistory({ count: 24 });
    // 2030-12: the latest twelve CLOSED reports are 2031-01 … 2031-12, so the
    // opened report is not part of latest-global history.
    const selected = uiV2LongHistoryFirstMonthId + 11;
    const { mount, state } = setup(`/v2/reports/${selected}`, { monthId: selected });
    state.months = long.months;
    state.composition = long.history;
    const view = mount();

    const twelve = await screen.findByTestId("report-history");
    expect(twelve).toHaveAttribute("data-point-count", "12");
    expect(twelve).toHaveAttribute("data-window-first-id", String(uiV2LongHistoryFirstMonthId));
    expect(twelve).toHaveAttribute("data-window-last-id", String(selected));
    expect(view.container.querySelector('[data-highlight-key="2030-12"]')).not.toBeNull();
    expect(screen.queryByText(/Показано 12 закрытых отчётов/)).toBeNull();

    fireEvent.click(
      within(screen.getByTestId("report-panel-report-history-title")).getByRole("button", {
        name: "3 месяца",
      }),
    );
    const three = screen.getByTestId("report-history");
    expect(three).toHaveAttribute("data-point-count", "3");
    expect(three).toHaveAttribute("data-window-first-id", String(uiV2LongHistoryFirstMonthId + 9));
    expect(three).toHaveAttribute("data-window-last-id", String(selected));
    expect(view.container.querySelector('[data-highlight-key="2030-12"]')).not.toBeNull();

    fireEvent.click(
      within(screen.getByTestId("report-panel-report-history-title")).getByRole("button", {
        name: "Всё время",
      }),
    );
    expect(screen.getByTestId("report-history")).toHaveAttribute("data-point-count", "24");
    expect(view.container.querySelector('[data-highlight-key="2030-12"]')).not.toBeNull();
  });
});
