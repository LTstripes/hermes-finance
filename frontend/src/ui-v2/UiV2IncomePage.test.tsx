import { incomeSeriesFixture } from "../test/totalIncomeFixture";
import { payrollFixture } from "../test/monthSalaryTaxFixtures";
import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { GoalSummary } from "../api/goals";
import type {
  CashFlowLadder,
  IncomePlanSummary,
  PlanVsActualRow,
  SavingAllocation,
} from "../api/types";
import { createQueryClient } from "../queryClient";
import { makeUiV2Goals, makeUiV2PassiveHistory, uiV2Months } from "../test/uiV2Fixtures";
import UiV2IncomePage from "./UiV2IncomePage";
import { localDay } from "./payoutPeriod";

const money = (amount: string) => ({ amount, currency: "RUB" });

function makeIncomeSummary({ zero = false }: { zero?: boolean } = {}): IncomePlanSummary {
  const amount = (value: string) => money(zero ? "0.00" : value);
  return {
    month: {
      id: 91,
      year: 2031,
      month: 7,
      status: "closed",
      snapshot_date: "2031-07-31",
      source: "manual",
    },
    forecast_version: "v1",
    expense_report_partial: null,
    forecast: {
      annual_total: amount("252000.00"),
      monthly_total: amount("21000.00"),
      breakdown: {
        expected_deposit_interest: amount("6750.00"),
        expected_coupon_net: amount("5000.00"),
        expected_dividend_component: amount("4000.00"),
        other_expected_capital_income: amount("0.00"),
      },
      is_approximate: true,
      warnings: ["Дивиденды оценены по подтверждённому среднему."],
      dividend_average: amount("4000.00"),
      configured_start_month: null,
      dividend_month_keys_used: ["2031-02", "2031-04", "2031-05", "2031-07"],
    },
    coverage: {
      forecast_monthly: amount("21000.00"),
      actual_average: amount("15300.00"),
      mandatory_expenses: amount("60000.00"),
      coverage_pct: zero ? "0.00" : "35.00",
      actual_mandatory_expense_coverage_pct: zero ? "0.00" : "25.50",
      passive_income_minus_mandatory_expenses: zero ? amount("0.00") : money("-39000.00"),
      goal_target: money("50000.00"),
      goal_progress_pct: zero ? "0.00" : "30.60",
      is_approximate: true,
      warnings: [],
    },
    cash_balance: {
      total: amount("803900.00"),
      breakdown: { saving_allocations: amount("25000.00") },
    },
    warnings: [],
  };
}

function makeLadder(zero = false): CashFlowLadder {
  const eventAmount = money(zero ? "0.00" : "8500.00");
  const principal = money(zero ? "0.00" : "100000.00");
  const event = {
    source_kind: "provider" as const,
    source_id: 701,
    expected_date: "2031-08-14",
    flow_type: "income",
    component: "coupon" as const,
    account_id: 3,
    account_name: "Синтетический брокерский счёт",
    instrument_id: 11,
    instrument_name: "Синтетическая облигация",
    expected_net_amount: eventAmount,
    is_approximate: false,
    source: "synthetic",
    provider: "synthetic",
    provider_instrument_uid: null,
    provider_identity_key: null,
    reconciliation_id: null,
    counting_decision: null,
    linked_manual_id: null,
    linked_provider_payout_id: null,
    source_as_of_date: "2031-07-31",
  };
  const redemption = {
    ...event,
    source_id: 702,
    component: "redemption_principal" as const,
    expected_net_amount: principal,
  };
  const window = {
    days: 30,
    from_date: "2031-08-01",
    to_date: "2031-08-31",
    passive_income: eventAmount,
    redemption_principal: principal,
    total_cash_flow: money(zero ? "0.00" : "108500.00"),
    items: [event, redemption],
  };
  return {
    as_of_date: "2031-07-31",
    forecast_version: "v1",
    months: [
      {
        year: 2031,
        month: 8,
        coupon: eventAmount,
        dividend: money("0.00"),
        deposit_interest: money("0.00"),
        other_capital_income: money("0.00"),
        redemption_principal: principal,
        passive_income: eventAmount,
        total_cash_flow: money(zero ? "0.00" : "108500.00"),
        is_approximate: false,
        items: [event, redemption],
      },
    ],
    upcoming_14_days: { ...window, days: 14, to_date: "2031-08-15", items: [event] },
    upcoming_30_days: window,
    warnings: [],
  };
}

const budget: PlanVsActualRow[] = [
  {
    category: "Жильё",
    expense_type: "mandatory",
    planned: money("50000.00"),
    actual: money("48000.00"),
  },
  { category: "Связь", expense_type: "mandatory", planned: null, actual: money("3000.00") },
];

const savings: SavingAllocation[] = [
  {
    id: 801,
    reporting_month_id: 91,
    destination: "Резерв",
    amount: money("25000.00"),
    notes: null,
  },
];

function selectedHistory(monthId: number, history = makeUiV2PassiveHistory()) {
  const month = uiV2Months.find((candidate) => candidate.id === monthId);
  const point = history.points.find((candidate) => candidate.reporting_month_id === monthId);
  if (!month || !point || !history.selected_report)
    throw new Error("Synthetic history is incomplete");
  if (monthId === history.selected_report.reporting_month_id) return history;
  return {
    ...history,
    selected_report: {
      ...history.selected_report,
      reporting_month_id: month.id,
      year: month.year,
      month: month.month,
      snapshot_date: month.snapshot_date,
      passive_income_actual: point.passive_income_actual,
    },
  };
}

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="test-location">{`${location.pathname}${location.search}`}</output>;
}

function setup(path = "/v2/income") {
  const client = createQueryClient();
  const reads: string[] = [];
  const state: {
    months: typeof uiV2Months;
    summary: IncomePlanSummary;
    history: ReturnType<typeof makeUiV2PassiveHistory>;
    total: ReturnType<typeof incomeSeriesFixture>;
    ladder: CashFlowLadder;
    goals: GoalSummary[];
    budget: PlanVsActualRow[];
    savings: SavingAllocation[];
    monthsError: boolean;
    summaryError: boolean;
    historyError: boolean;
    ladderError: boolean;
    goalsError: boolean;
    budgetError: boolean;
    coverageReport: number;
    savingsError: boolean;
  } = {
    months: uiV2Months,
    summary: makeIncomeSummary(),
    history: makeUiV2PassiveHistory(),
    total: incomeSeriesFixture(makeUiV2PassiveHistory()),
    ladder: makeLadder(),
    goals: makeUiV2Goals(),
    budget,
    savings,
    monthsError: false,
    summaryError: false,
    historyError: false,
    ladderError: false,
    goalsError: false,
    budgetError: false,
    coverageReport: 91,
    savingsError: false,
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
      if (url.pathname === "/api/months") {
        data = state.months;
        failed = state.monthsError;
      } else if (url.pathname.startsWith("/api/incomes/payroll/")) {
        data = payrollFixture(Number(url.pathname.split("/").at(-1)));
      } else if (url.pathname === "/api/months/91/income-plan-overview") {
        expect(url.searchParams.get("forecast_version")).toBe("v1");
        data = { summary: state.summary, ladder: state.ladder };
        failed = state.summaryError || state.ladderError;
      } else if (url.pathname === "/api/months/91/income-plan-summary") {
        expect(url.searchParams.get("forecast_version")).toBe("v1");
        data = state.summary;
        failed = state.summaryError;
      } else if (url.pathname === "/api/analytics/total-income") {
        data = state.total;
      } else if (url.pathname === "/api/spending/life-coverage") {
        const figures = {
          passive: "70.00",
          expenses: "200.00",
          ordinary: "100.00",
          expenses_pct: "35.00",
          ordinary_pct: "70.00",
        };
        data = {
          latest_closed_report_id: state.coverageReport,
          history_start: "2031-05",
          totals: {
            ...figures,
            remaining: "80.00",
            impact: "220.00",
            remaining_pct: "36.36",
            unknown: "60.00",
          },
          months: [
            { ...figures, month: "2031-05", accounts: 2 },
            {
              month: "2031-06",
              accounts: 3,
              passive: "0.00",
              expenses: "0.00",
              ordinary: "0.00",
              expenses_pct: null,
              ordinary_pct: null,
            },
          ],
          scope_changed: true,
          peak: { month: "2031-05", share: "100.00" },
          excluded: [{ month: "2031-07", reasons: ["partial_statement"] }],
          groups: [{ month: "2031-05", category: "Транспорт", amount: "80.00" }],
        };
      } else if (url.pathname === "/api/analytics/passive-income") {
        const monthId = Number(url.searchParams.get("reporting_month_id"));
        data = selectedHistory(monthId, state.history);
        failed = state.historyError;
      } else if (url.pathname === "/api/months/91/cash-flow-ladder") {
        expect(url.searchParams.get("forecast_version")).toBe(state.ladder.forecast_version);
        data = state.ladder;
        failed = state.ladderError;
      } else if (url.pathname === "/api/goals/summary") {
        expect(url.searchParams.get("reporting_month_id")).toBe("91");
        expect(url.searchParams.get("forecast_version")).toBe("v1");
        data = state.goals;
        failed = state.goalsError;
      } else if (url.pathname === "/api/planned-budget/comparison") {
        expect(url.searchParams.get("month_id")).toBe("91");
        data = state.budget;
        failed = state.budgetError;
      } else if (url.pathname === "/api/savings") {
        expect(url.searchParams.get("month_id")).toBe("91");
        data = state.savings;
        failed = state.savingsError;
      } else {
        throw new Error(`Unexpected API: ${url.pathname}`);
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
            <Route path="v2/income" element={<UiV2IncomePage />} />
            <Route path="monthly-close" element={<h1>Monthly Close</h1>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }
  return { mount, reads, state };
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("UI v2 Income and plans", () => {
  it("keeps same-month diary ratios separate from mandatory coverage and rejects a stale scope", async () => {
    const { mount, state, reads } = setup();
    state.coverageReport = 89;
    mount();
    const open = await screen.findByText(/Какую часть расходов покрыл/);
    expect(reads.some((read) => read.includes("life-coverage"))).toBe(false);
    await userEvent.click(open);
    expect(await screen.findByText(/Не удалось сопоставить/)).toBeVisible();
    expect(screen.queryByText("Размеченная часть обычной жизни")).toBeNull();
    state.coverageReport = 91;
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    const table = await screen.findByRole("table", { name: "Покрытие расходов по месяцам" });
    expect(table).toHaveTextContent("70,00%");
    expect(table).toHaveTextContent("35,00%");
    expect(table).toHaveTextContent(/0\s₽ · —/);
    expect(screen.getByText("Размеченная часть обычной жизни")).toBeVisible();
    expect(screen.getByText(/Сравнимость месяцев/)).toHaveTextContent("100,00%");
    expect(screen.getByText(/выписки за часть месяца/)).toBeVisible();
    expect(screen.getByText(/Осталось разобрать/)).toHaveTextContent(/80\s₽.*36,36%.*60\s₽/);
    expect(screen.getByRole("link", { name: /Транспорт/ })).toHaveAttribute(
      "href",
      "/v2/spending/analysis?month=2031-05&bucket=unknown",
    );
    expect(screen.getByTestId("income-coverage")).toBeVisible();
  });

  it("replaces an absent plan with month navigation and hides only confirmed zero savings", async () => {
    const { mount, state } = setup();
    state.budget = state.budget.map((row) => ({ ...row, planned: null }));
    state.savings = state.savings.map((row) => ({ ...row, amount: money("0.00") }));
    state.summary.cash_balance.breakdown.saving_allocations = money("0.00");
    mount();
    const link = await screen.findByRole("link", { name: "Статьи расходов — в месяце" });
    expect(link).toHaveAttribute("href", "/v2/close?month=91&panel=budget");
    expect(screen.queryByRole("table", { name: "План и факт расходов" })).toBeNull();
    expect(screen.getByTestId("income-coverage")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Накопления" })).toBeNull();
  });

  it("keeps nonzero savings total visible even when individual rows are zero", async () => {
    const { mount, state } = setup();
    state.savings = state.savings.map((row) => ({ ...row, amount: money("0.00") }));
    mount();
    expect(await screen.findByRole("heading", { name: "Накопления" })).toBeVisible();
    expect(await screen.findByText("Всего за месяц")).toBeVisible();
  });

  it("hides zero deposit estimates and shows a repeated deposit name once", async () => {
    const { mount, state } = setup();
    state.ladder.upcoming_30_days.deposit_estimates = [
      {
        deposit_id: 1,
        name: "Вклад А",
        account_name: "Вклад А",
        amount: money("321.00"),
        included_in_forecast: true,
      },
      {
        deposit_id: 2,
        name: "Нулевой вклад",
        account_name: "Банк",
        amount: money("0.00"),
        included_in_forecast: true,
      },
    ];
    mount();
    const details = await screen.findByLabelText("Ожидаемые проценты по вкладам");
    expect(details).not.toHaveAttribute("open");
    fireEvent.click(within(details).getByText("Проценты по вкладам · 30 дней"));
    expect(within(details).getByRole("cell", { name: "Вклад А" })).toBeVisible();
    expect(within(details).queryByText("Нулевой вклад")).toBeNull();
    expect(details).not.toHaveTextContent("Вклад А · Вклад А");
  });

  it.each([
    [0, "0.00"],
    [1, "12.00"],
    [5, "60.00"],
    [6, "72.00"],
  ] as const)(
    "shows up to five dated payments out of %i and the full total",
    async (count, total) => {
      const { mount, state, reads } = setup();
      const ladder = state.ladder;
      const selected = ladder.upcoming_30_days;
      const day = localDay();
      const sample = selected.items[0];
      selected.items = Array.from({ length: count }, (_, index) => ({
        ...sample,
        source_id: 400 + index,
        expected_date: day,
        expected_net_amount: money("12.00"),
      }));
      selected.passive_income = selected.forecast_passive_income = money(total);
      selected.redemption_principal = money("0.00");
      mount();
      const panel = await screen.findByTestId("income-window-30");
      expect(within(panel).queryAllByTestId(/^income-event-/)).toHaveLength(Math.min(count, 5));
      if (count) {
        expect(screen.getByTestId("income-upcoming-passive").title).toContain(total.split(".")[0]);
        expect(panel).toHaveTextContent(`Прогноз дохода ≈ ${total.split(".")[0]} ₽`);
      } else {
        expect(screen.queryByTestId("income-upcoming-passive")).toBeNull();
        expect(panel).toHaveTextContent("Нет известных событий");
        expect(panel).not.toHaveTextContent("0 ₽");
      }
      expect(panel.textContent?.includes("Первые 5 из 6")).toBe(count === 6);
      expect(reads.some((url) => url.includes(`from_date=${day}`))).toBe(true);
      expect(screen.getByRole("button", { name: "От сегодня" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(screen.getByRole("link", { name: "Все выплаты →" })).toHaveAttribute(
        "href",
        "/v2/data/payouts?month=91&payoutRange=30&payoutStart=today",
      );
    },
  );

  it.each(["unresolved", "expired", "estimated", "zero"] as const)(
    "separates principal, missing income and real zero for a %s selection",
    async (mode) => {
      vi.useFakeTimers({ toFake: ["Date"] });
      vi.setSystemTime(new Date(2031, 7, 1, 12));
      const { mount, state } = setup("/v2/income?payoutRange=14");
      const ladder = state.ladder;
      const window = ladder.upcoming_14_days;
      window.items = [
        mode === "zero"
          ? { ...window.items[0], expected_net_amount: money("0.00") }
          : ladder.upcoming_30_days.items[1],
      ];
      window.passive_income = money("0.00");
      if (mode === "zero") window.redemption_principal = money("0.00");
      if (mode === "estimated") {
        window.forecast_passive_income = window.deposit_interest_estimate = money("80.00");
        window.deposit_estimates = [
          {
            deposit_id: 1,
            name: "Вклад",
            account_name: "Банк",
            included_in_forecast: true,
            amount: money("80.00"),
          },
        ];
      }
      ladder.period = {
        from_date: "2031-08-01",
        to_date: "2032-08-01",
        source_to_date: mode === "expired" ? "2031-08-05" : "2032-07-31",
        last_checked_at: null,
        unknown_months: mode === "expired" ? [] : ["2031-08"],
        passive_income: window.passive_income,
        redemption_principal: window.redemption_principal,
        deposit_interest: money("0.00"),
        final_month_items: [],
        earlier_items: [],
      };
      mount();
      const panel = await screen.findByTestId("income-window-14");
      if (mode === "zero") {
        expect(screen.getByTestId("income-upcoming-passive")).toHaveTextContent("≈ 0 ₽");
        expect(panel).toHaveTextContent("Возврат номинала · —");
      } else {
        expect(panel).toHaveTextContent("Возврат номинала · 100 000 ₽");
        expect(panel).not.toHaveTextContent("≈ 0 ₽");
        if (mode === "estimated")
          expect(panel).toHaveTextContent("Только оценка процентов по вкладам ≈ 80 ₽");
        else {
          expect(screen.queryByTestId("income-upcoming-passive")).toBeNull();
          expect(panel).toHaveTextContent("Прогноз дохода —");
        }
      }
    },
  );

  it("limits unresolved dates to the selected days and keeps past issues visible without amounts", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2031, 7, 1, 12));
    const { mount, state } = setup("/v2/income?payoutRange=14");
    const ladder = state.ladder;
    ladder.period = {
      from_date: "2031-08-01",
      to_date: "2032-08-01",
      source_to_date: "2032-07-31",
      last_checked_at: null,
      unknown_months: ["2031-08"],
      unresolved_dates: ["2031-08-15"],
      earlier_unresolved_dates: ["2031-07-31"],
      passive_income: money("8500.00"),
      redemption_principal: money("100000.00"),
      deposit_interest: money("0.00"),
      final_month_items: [],
      earlier_items: [],
    };
    mount();
    const panel = await screen.findByTestId("income-window-14");
    expect(panel).toHaveTextContent("Прошлые выплаты требуют сверки с поступлениями за 31.07.2031");
    expect(panel).not.toHaveTextContent("Часть выплат требует сверки");
    fireEvent.click(screen.getByRole("button", { name: "30 дней" }));
    expect(await screen.findByTestId("income-window-30")).toHaveTextContent(
      "Часть выплат требует сверки",
    );
  });

  it("opens a named saved version with the same start, horizon and calendar link", async () => {
    const { mount, state, reads } = setup(
      "/v2/income?month=91&payoutRange=14&payoutStart=today&payoutVersion=v2",
    );
    state.ladder.forecast_version = "v2";
    mount();
    expect(await screen.findByTestId("income-window-14")).toHaveTextContent("версия «v2»");
    expect(reads).toContain(
      `GET /api/months/91/cash-flow-ladder?forecast_version=v2&from_date=${localDay()}`,
    );
    expect(screen.getByRole("link", { name: "Все выплаты →" })).toHaveAttribute(
      "href",
      "/v2/data/payouts?month=91&payoutRange=14&payoutStart=today&forecast=history&payoutVersion=v2",
    );
  });

  it("includes the final partial month in the dated annual total and chart", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2031, 7, 2, 12));
    const { mount, state } = setup("/v2/income?payoutRange=12");
    const { ladder } = state;
    const final = {
      ...ladder.months[0].items[0],
      source_id: 800,
      expected_date: "2032-08-01",
      expected_net_amount: money("789.00"),
    };
    ladder.period = {
      from_date: "2031-08-02",
      to_date: "2032-08-02",
      source_to_date: "2032-07-31",
      last_checked_at: null,
      unknown_months: [],
      passive_income: money("9289.00"),
      redemption_principal: money("100000.00"),
      deposit_interest: money("0.00"),
      final_month_items: [final],
      earlier_items: [],
    };
    mount();
    const panel = await screen.findByTestId("income-window-12");
    expect(panel).toHaveTextContent("Доход по датам ≈ 9 289 ₽");
    expect(panel).toHaveTextContent("01.08.2032");
    expect(panel).toHaveTextContent("Дальше видны только сохранённые выплаты");
    fireEvent.click(screen.getByRole("button", { name: /По датам за 12 месяцев/ }));
    const chart = screen.getByRole("group", { name: "Ожидаемые выплаты" });
    fireEvent.focus(within(chart).getByRole("button", { name: /Август.*2032/ }));
    expect(screen.getByRole("tooltip")).toHaveTextContent("По датам · 789 ₽");
    expect(screen.getByRole("tooltip")).not.toHaveTextContent("Проценты без даты");
  });

  it("separates overdue plans from an empty window beyond the saved horizon", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2033, 0, 2, 12));
    const { mount, state } = setup();
    const ladder = makeLadder(true);
    state.ladder = ladder;
    ladder.period = {
      from_date: "2033-01-02",
      to_date: "2034-01-02",
      source_to_date: "2032-07-31",
      last_checked_at: null,
      unknown_months: [],
      passive_income: money("0.00"),
      redemption_principal: money("0.00"),
      deposit_interest: money("0.00"),
      final_month_items: [],
      earlier_items: [{ ...makeLadder().upcoming_30_days.items[0], is_confirmed: true }],
    };
    ladder.months = [];
    ladder.upcoming_30_days = {
      ...ladder.upcoming_30_days,
      from_date: "2033-01-02",
      to_date: "2033-02-01",
      items: [],
    };
    mount();
    const panel = await screen.findByTestId("income-window-30");
    expect(panel).toHaveTextContent("02.01.2033 — 31.01.2033 включительно");
    expect(panel).toHaveTextContent("Срок прогноза по снимку истёк 30.07.2032");
    expect(panel).toHaveTextContent("Прогноз дохода —");
    expect(panel).toHaveTextContent("Дата прошла, поступление не подтверждено · 1");
    expect(screen.queryByTestId("income-upcoming-passive")).toBeNull();
    expect(within(panel).queryAllByTestId(/^income-event-/)).toHaveLength(0);
    fireEvent.click(within(panel).getByText(/Дата прошла/));
    expect(within(panel).getByText("8 500 ₽")).toBeVisible();
  });

  it("keeps a historical report, its explicit period and its source on the calendar link", async () => {
    const { mount, reads } = setup("/v2/income?month=91&forecast=history&payoutRange=14");
    mount();
    await screen.findByTestId("income-window-14");
    expect(screen.getByRole("button", { name: "От даты отчёта" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("link", { name: "Все выплаты →" })).toHaveAttribute(
      "href",
      "/v2/data/payouts?month=91&payoutRange=14&payoutStart=report&forecast=history",
    );
    expect(reads).toContain(
      "GET /api/months/91/cash-flow-ladder?forecast_version=v1&from_date=2031-07-31",
    );
    expect(reads.every((url) => url.startsWith("GET "))).toBe(true);
  });

  it("renders the passive income figures, removes forecast/goals and keeps principal separate", async () => {
    const { mount, reads } = setup();
    mount();

    expect(await screen.findByRole("heading", { name: "Доходы" })).toBeVisible();
    await screen.findByTestId("income-average");
    expect(await screen.findByRole("region", { name: "Налог на зарплату" })).toHaveTextContent(
      "Удержано по записи 14 000,01 ₽",
    );
    const headlines = screen.getByRole("region", { name: "Главные показатели дохода" });
    expect(within(headlines).getByRole("button", { name: /Доход в месяц/ })).toHaveTextContent(
      "Среднее за 4 из 12 мес.",
    );
    expect(
      within(headlines).getByRole("button", { name: /Покрытие обязательных расходов/ }),
    ).toHaveTextContent("25,5%");
    expect(screen.getByRole("region", { name: "В среднем за месяц" })).toHaveTextContent(
      "13,3% дохода · 4 из 12 мес.",
    );
    expect(within(headlines).getByTestId("income-upcoming-passive")).toBeVisible();
    expect(await screen.findByTestId("income-selected-actual")).toHaveTextContent("17 500 ₽");
    expect(screen.getByTestId("income-average")).toHaveTextContent("15 300 ₽");
    expect(screen.getByTestId("income-upcoming-passive")).toHaveTextContent("8 500 ₽");
    expect(screen.getByTestId("income-event-provider-702")).toHaveTextContent(
      "100 000 ₽ · не доход",
    );
    expect(screen.queryByTestId("income-forecast-panel")).toBeNull();
    expect(screen.queryByTestId("income-goals-panel")).toBeNull();
    expect(reads.some((read) => read.includes("/api/goals/summary"))).toBe(false);
    expect(screen.getByRole("link", { name: "Доходы" })).toHaveAttribute("aria-current", "page");
    expect(reads.every((read) => read.startsWith("GET "))).toBe(true);
  });

  it.each([false, true])(
    "shows dated interest independently of deposit snapshots (%s)",
    async (available) => {
      const { mount, state } = setup();
      const month = state.ladder.months[0];
      const interest = {
        ...month.items[0],
        component: "deposit_interest",
        flow_type: "interest",
        expected_net_amount: money("500.00"),
      };
      month.items = [interest];
      month.coupon = money("0.00");
      month.passive_income = month.deposit_interest = money(available ? "700.00" : "0.00");
      Object.assign(state.ladder.upcoming_30_days, {
        passive_income: money("500.00"),
        items: [interest],
        deposit_interest_estimate: money("0.00"),
        forecast_passive_income: money("500.00"),
        deposit_estimates: available
          ? [
              {
                deposit_id: 1,
                name: "Вклад",
                account_name: "Банк",
                included_in_forecast: false,
                amount: money("700.00"),
              },
            ]
          : [],
      });
      mount();
      await screen.findByTestId("income-upcoming-passive");
      const forecast = screen.getByRole("button", { name: /Ждём за 30 дней/ });
      expect(forecast).toHaveTextContent("500 ₽ по датам");
      if (!available) {
        expect(forecast).toHaveTextContent("нет снимков вкладов");
        expect(forecast).not.toHaveTextContent("+ ≈ 0 ₽");
      }
      fireEvent.click(forecast);
      const chart = screen.getByRole("group", { name: "Ожидаемые выплаты" });
      fireEvent.focus(within(chart).getByRole("button", { name: /Август/ }));
      const tip = screen.getByRole("tooltip");
      expect(tip).toHaveTextContent("По датам · 500 ₽");
      if (available) {
        expect(tip).toHaveTextContent("Проценты без даты · ≈ 700 ₽");
        expect(tip).not.toHaveTextContent("1 200 ₽");
        expect(screen.getByText(/Оценка по вкладам может включать/)).toBeVisible();
      } else {
        expect(tip).not.toHaveTextContent("Проценты без даты");
        expect(screen.getByText(/Нет снимков вкладов/)).toBeVisible();
      }
      fireEvent.click(screen.getByRole("button", { name: "12 месяцев" }));
      expect(screen.getByTestId("income-ladder-panel")).toHaveTextContent("Доход по датам · 500 ₽");
    },
  );

  it("includes the server period estimate once and leaves dated and monthly amounts intact", async () => {
    const { mount, state } = setup();
    state.ladder.upcoming_30_days = {
      ...state.ladder.upcoming_30_days,
      deposit_interest_estimate: money("1234.56"),
      forecast_passive_income: money("9734.56"),
      forecast_total_cash_flow: money("109734.56"),
      deposit_estimates: [
        {
          deposit_id: 99,
          included_in_forecast: true,
          name: "Синтетический вклад",
          account_name: "Банк",
          amount: money("1234.56"),
        },
      ],
    };
    mount();
    // Overview figures read in whole rubles (P 12.2); the exact sum stays on hover.
    expect(await screen.findByTestId("income-upcoming-passive")).toHaveTextContent("9 735 ₽");
    expect(
      screen.getByTestId("income-upcoming-passive").getAttribute("title")?.replaceAll(" ", " "),
    ).toBe("9 734,56 ₽");
    const disclosure = await screen.findByLabelText("Ожидаемые проценты по вкладам");
    expect(disclosure).not.toHaveAttribute("open");
    fireEvent.click(within(disclosure).getByText("Проценты по вкладам · 30 дней"));
    const table = disclosure;
    expect(table).toHaveTextContent("Синтетический вклад · Банк");
    expect(table).toHaveTextContent("1 235 ₽");
    expect(table).toHaveTextContent("дата выплаты неизвестна");
    expect(table.querySelector("time")).toBeNull();
    expect(screen.getByTestId("income-window-30")).not.toHaveTextContent("пассивно");
    expect(screen.getByRole("button", { name: /Ждём за 30 дней/ })).toHaveTextContent(
      "8 500 ₽ по датам + ≈ 1 235 ₽ по вкладам",
    );
    fireEvent.click(screen.getByRole("button", { name: "14 дней" }));
    expect(screen.getByTestId("income-upcoming-passive")).toHaveTextContent("8 500 ₽");
    expect(table).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Все выплаты →" })).toHaveAttribute(
      "href",
      "/v2/data/payouts?month=91&payoutRange=14&payoutStart=today",
    );
    expect(screen.getByTestId("income-coverage")).toHaveTextContent("44 700 ₽");
    if (!HTMLDialogElement.prototype.showModal) {
      HTMLDialogElement.prototype.showModal = function () {
        this.open = true;
      };
      HTMLDialogElement.prototype.close = function () {
        this.open = false;
      };
    }
    fireEvent.click(screen.getByRole("button", { name: "Факт и прогноз →" }));
    const panel = await screen.findByRole("dialog");
    expect(panel).toHaveTextContent("В среднем · 25,5%");
    expect(panel).toHaveTextContent("Прогноз · 35,0%");
    expect(panel).toHaveTextContent("Остаток по прогнозу");
  });

  it("puts the payout ladder before the plan, has shared tabs and keeps event columns semantic", async () => {
    const { mount } = setup();
    mount();

    await screen.findByTestId("income-history-91");
    const panelOrder = Array.from(
      document.querySelectorAll<HTMLElement>('[data-testid$="-panel"]'),
    ).map((panel) => panel.dataset.testid);
    expect(panelOrder).toEqual([
      "income-ladder-panel",
      "income-history-panel",
      "income-plan-panel",
    ]);

    const tabs = within(screen.getByRole("navigation", { name: "Разделы дохода и планов" }));
    expect(tabs.getAllByRole("link")).toHaveLength(5);
    expect(tabs.getByRole("link", { name: "Налоги и ИИС" })).toHaveAttribute(
      "href",
      "/v2/income/tax-iis?month=91",
    );
    expect(screen.queryByText("Ещё по доходу:")).toBeNull();

    const ladder = screen.getByTestId("income-ladder-panel");
    const controls = within(ladder).getByRole("group", { name: "Окно ожидаемых выплат" });
    expect(controls).toHaveAttribute("aria-controls", "income-ladder-content");

    const selectedWindow = within(ladder).getByTestId("income-window-30");
    const coupon = within(selectedWindow).getByTestId("income-event-provider-701");
    expect(coupon.children).toHaveLength(3);
    expect(coupon.children[0]).toHaveTextContent("Купон");
    expect(coupon.children[1]).toHaveTextContent("Синтетическая облигация");
    expect(coupon.children[1]).toHaveTextContent("Синтетический брокерский счёт");
    expect(coupon.children[2]).toHaveTextContent("8 500 ₽");
    // The source is named once for the window, not in every row.
    expect(coupon).not.toHaveTextContent("внешний источник");
    expect(within(selectedWindow).queryByText(/^Источник:/)).toBeNull();

    const principal = within(selectedWindow).getByTestId("income-event-provider-702");
    expect(within(principal).getByTitle("Возврат основной суммы")).toHaveTextContent("Погашение");
    expect(principal.children[2]).toHaveTextContent("100 000 ₽ · не доход");
  });

  it("names the source in each row when manual and external payouts share a window", async () => {
    const { mount, state } = setup();
    const window = state.ladder.upcoming_30_days;
    window.items = window.items.map((event) =>
      event.component === "coupon" ? event : { ...event, source_kind: "manual", source_id: 703 },
    );
    mount();

    const selectedWindow = await screen.findByTestId("income-window-30");
    const external = within(selectedWindow).getByTestId("income-event-provider-701");
    const manual = within(selectedWindow).getByTestId("income-event-manual-703");
    expect(external.children[1]).toHaveTextContent(
      "Синтетический брокерский счёт · внешний источник",
    );
    expect(manual.children[1]).toHaveTextContent("Синтетический брокерский счёт · введено вручную");
    // No shared "Источник: …" line that would name both without saying which row is which.
    expect(within(selectedWindow).queryByText(/^Источник:/)).toBeNull();
  });

  it("keeps planning context on latest CLOSED while history selection changes the factual breakdown", async () => {
    const { mount, reads } = setup();
    mount();

    await screen.findByTestId("income-history-91");
    fireEvent.change(
      screen.getByRole("combobox", { name: "Отчёт для разбивки фактического дохода" }),
      {
        target: { value: "90" },
      },
    );

    expect(await screen.findByTestId("test-location")).toHaveTextContent("/v2/income?month=90");
    expect(screen.getByRole("option", { name: /Апрель\s2031/ })).toBeVisible();
    await screen.findByTestId("income-average");
    expect(screen.getByTestId("income-average")).toHaveTextContent("15 300 ₽");
    expect(
      reads.filter((read) => read.includes("/api/months/91/income-plan-overview")).length,
    ).toBe(1);
    expect(reads.some((read) => /income-plan-summary|cash-flow-ladder/.test(read))).toBe(false);
    expect(reads.some((read) => read.includes("reporting_month_id=90"))).toBe(true);
    const tabs = within(screen.getByRole("navigation", { name: "Разделы дохода и планов" }));
    expect(tabs.getByRole("link", { name: "Выплаты" })).toHaveAttribute(
      "href",
      screen.getByRole("link", { name: "Все выплаты →" }).getAttribute("href"),
    );
  });

  it.each(["12", "999"])(
    "keeps the latest historical average when factual month %s is invalid or not CLOSED",
    async (monthId) => {
      const { mount, reads } = setup(`/v2/income?month=${monthId}`);
      mount();

      expect(await screen.findByTestId("income-average")).toHaveTextContent("15 300 ₽");
      expect(screen.getByTestId("income-history-panel")).toHaveTextContent(
        "Выбери только закрытый отчёт для фактической разбивки",
      );
      expect(
        reads.some((read) =>
          read.includes(`/api/analytics/passive-income?reporting_month_id=${monthId}`),
        ),
      ).toBe(false);
    },
  );

  it("does not turn an empty average window into a measured zero", async () => {
    const { mount, state } = setup();
    state.summary = makeIncomeSummary({ zero: true });
    state.history = makeUiV2PassiveHistory({ zero: true });
    state.history.average.average.amount = "0.00";
    state.history.average.count_months = 0;
    state.history.average.months_used = [];
    state.goals = makeUiV2Goals({ zero: true });
    state.ladder = makeLadder(true);
    mount();

    expect(await screen.findByTestId("income-average")).toHaveTextContent("Недоступно");
    expect(screen.getByText(/Пока нет данных/)).toBeVisible();
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Период среднего дохода" }));
    expect(screen.getByRole("tooltip")).toHaveTextContent("0 из 12 закрытых отчётов");
    expect(screen.getByTestId("income-average")).not.toHaveTextContent("0 ₽");
    expect(screen.getByTestId("income-upcoming-passive")).toHaveTextContent("0 ₽");
  });

  it("fails planning or one secondary read closed without blanking confirmed siblings", async () => {
    const planningUnavailable = setup();
    planningUnavailable.state.summaryError = true;
    planningUnavailable.mount();
    expect(await screen.findByTestId("income-upcoming-passive")).toBeVisible();
    expect(await screen.findByTestId("income-average")).toHaveTextContent("15 300 ₽");
    expect(screen.getByText("Покрытие расходов временно недоступно")).toBeVisible();
    cleanup();
    vi.unstubAllGlobals();

    const partial = setup();
    partial.state.ladderError = true;
    partial.state.budgetError = true;
    partial.mount();
    expect(await screen.findByTestId("income-coverage")).toBeVisible();
    expect(await screen.findByTestId("income-average")).toHaveTextContent("15 300 ₽");
    expect(
      within(screen.getByTestId("income-ladder-panel")).getByText("Данные временно недоступны"),
    ).toBeVisible();
    expect(
      within(screen.getByTestId("income-plan-panel")).getByText("Данные временно недоступны"),
    ).toBeVisible();
  });

  it("draws closed factual months oldest-first as bars and keeps the dropdown newest-first", async () => {
    const user = userEvent.setup();
    const { mount, state } = setup();
    mount();

    const list = await screen.findByRole("region", {
      name: "История фактического пассивного дохода",
    });
    const buttons = within(list).getAllByRole("button");
    expect(buttons.map((button) => button.dataset.testid)).toEqual([
      "income-history-88",
      "income-history-89",
      "income-history-90",
      "income-history-91",
    ]);
    expect(state.history.points.map((point) => point.reporting_month_id)).toEqual([88, 89, 90, 91]);
    expect(buttons[3]).toHaveAttribute("aria-pressed", "true");
    expect(buttons[3]).toHaveAccessibleName(/^Июль\s2031:\s17\s500\s₽$/);

    const select = screen.getByRole("combobox", {
      name: "Отчёт для разбивки фактического дохода",
    });
    const options = within(select).getAllByRole("option");
    expect(options.map((option) => option.textContent?.replaceAll("\u00a0", " "))).toEqual([
      "Июль 2031",
      "Май 2031",
      "Апрель 2031",
      "Февраль 2031",
    ]);
    expect(options.map((option) => option.getAttribute("value"))).toEqual(["91", "90", "89", "88"]);
    expect(screen.queryByRole("option", { name: /Август/ })).toBeNull();

    act(() => screen.getByTestId("income-history-89").focus());
    await user.keyboard("{ArrowRight}");
    expect(screen.getByTestId("income-history-90")).toHaveFocus();
    await user.keyboard("{Enter}");

    expect(await screen.findByTestId("test-location")).toHaveTextContent("/v2/income?month=90");
    expect(await screen.findByTestId("income-history-90")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/Источники\s+·\s+Май\s+2031/)).toBeVisible();
    expect(screen.getByTestId("income-average")).toHaveTextContent("15 300 ₽");
  });

  it("switches one chart, preserves facts apart from estimates and hides ratios without a base", async () => {
    const { mount, state, reads } = setup();
    state.summary = makeIncomeSummary({ zero: true });
    mount();
    const chart = await screen.findByRole("group", { name: "Состав дохода" });
    const first = within(chart).getAllByRole("button")[0];
    fireEvent.focus(first);
    expect(screen.getByRole("tooltip")).toHaveTextContent("Данные неполные");
    const tip = within(screen.getByRole("tooltip"));
    expect(tip.getAllByRole("term").map((item) => item.textContent)).toEqual([
      "Зарплата",
      "Премия",
      "Пассивный доход",
    ]);
    const amounts = tip.getAllByRole("definition");
    expect(amounts[0]).toHaveTextContent("нет данных");
    expect(amounts[1]).toHaveTextContent("0 ₽");
    const coverage = screen.getByRole("button", { name: /Покрытие обязательных расходов/ });
    expect(coverage).not.toHaveTextContent("%");
    fireEvent.click(coverage);
    expect(screen.queryByRole("group", { name: "Состав дохода" })).toBeNull();
    expect(screen.getByText("Для расчёта нужны положительные обязательные расходы")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /Ждём за 30 дней/ }));
    expect(screen.getByRole("link", { name: "Календарь →" })).toHaveAttribute(
      "href",
      "/v2/data/payouts?month=91&payoutRange=30&payoutStart=today",
    );
    expect(reads.filter((read) => read.includes("total-income"))).toHaveLength(1);
  });

  it("states plan and fact without calling a missing plan unset", async () => {
    const { mount, state } = setup();
    state.budget = [
      {
        category: "Жильё",
        expense_type: "mandatory",
        planned: money("50000.00"),
        actual: money("48000.00"),
      },
      { category: "Связь", expense_type: "mandatory", planned: null, actual: money("3000.00") },
      {
        category: "Подарки",
        expense_type: "discretionary",
        planned: money("1000.00"),
        actual: null,
      },
      {
        category: "Нулевой план",
        expense_type: "discretionary",
        planned: money("0.00"),
        actual: money("250.00"),
      },
      {
        category: "Нулевой план без факта",
        expense_type: "discretionary",
        planned: money("0.00"),
        actual: null,
      },
    ];
    mount();

    expect(await screen.findByText("Жильё")).toBeVisible();
    expect(screen.queryByText(/Отдельный план показывается/)).toBeNull();
    const plan = screen.getByTestId("income-plan-panel");
    const table = within(plan).getByRole("table", { name: "План и факт расходов" });
    expect(within(table).getByRole("columnheader", { name: "Факт" })).toBeVisible();
    expect(within(table).getByRole("columnheader", { name: "План" })).toBeVisible();
    const cells = (category: string) =>
      within(within(table).getByRole("rowheader", { name: category }).closest("tr") as HTMLElement)
        .getAllByRole("cell")
        .map((cell) => cell.textContent?.replaceAll(" ", " "));
    // Fact then plan; an absent value is a dash, never "not set" or zero.
    expect(cells("Жильё")).toEqual(["48 000 ₽", "50 000 ₽"]);
    expect(cells("Связь")).toEqual(["3 000 ₽", "—"]);
    expect(cells("Подарки")).toEqual(["—", "1 000 ₽"]);
    expect(cells("Нулевой план")).toEqual(["250 ₽", "0 ₽"]);
    expect(cells("Нулевой план без факта")).toEqual(["—", "0 ₽"]);
    // Mandatory rows are grouped apart from the rest, so the coverage figure is not mistaken for this list.
    expect(within(table).getByRole("columnheader", { name: "Обязательные" })).toBeVisible();
    expect(within(table).getByRole("columnheader", { name: "Остальные" })).toBeVisible();
    expect(plan).not.toHaveTextContent("Не задано");
  });

  it("stops planning reads when there is no CLOSED report", async () => {
    const { mount, state, reads } = setup();
    state.months = [uiV2Months[1]];
    mount();

    expect(await screen.findByRole("heading", { name: "Закрой первый отчёт" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Закрой первый месяц →" })).toHaveAttribute(
      "href",
      "/v2/close",
    );
    expect(screen.queryByTestId("income-average")).toBeNull();
    expect(reads).toEqual(["GET /api/months"]);
  });

  it.each([
    ["0.00", "0.00", false, "Не хватает 60 000 ₽/мес."],
    ["-100.00", "-0.17", false, "Не хватает 60 100 ₽/мес."],
    ["59999.99", "100.00", false, "Не хватает 0,01 ₽/мес."],
    ["60000.00", "100.00", false, "Доход равен учтённым расходам"],
    ["60001.00", "100.00", false, "Сверх учтённых расходов 1 ₽/мес."],
    ["60001.00", "100.00", true, "Покрытие только по известной части"],
  ] as const)(
    "shows the signed gap for %s without inferring completion from a rounded share (partial %s, %s)",
    async (amount, share, partial, label) => {
      const { mount, state } = setup();
      state.budget = [
        { category: "Жильё", expense_type: "mandatory", actual: money("60000.00"), planned: null },
      ];
      state.summary.expense_report_partial = partial;
      state.summary.coverage.actual_average = money(amount);
      state.summary.coverage.actual_mandatory_expense_coverage_pct = share;
      state.history.average.average = money(amount);
      mount();
      await screen.findByTestId("income-coverage");
      const headline = screen.getByRole("button", { name: /Покрытие обязательных расходов/ });
      expect(headline).toHaveTextContent(label);
      expect(headline).toHaveTextContent("В среднем · 4 из 12 мес.");
      if (partial) expect(headline).not.toHaveTextContent(/полностью|Сверх/);
    },
  );

  it("uses the same expense base, average and forecast for the headline and chart including gaps", async () => {
    const { mount, state } = setup();
    state.total.points[0].passive_actual = null;
    state.budget = [
      { category: "Аренда", expense_type: "mandatory", actual: money("60000.00"), planned: null },
      {
        category: "Детский сад",
        expense_type: "mandatory",
        actual: null,
        planned: money("1000.00"),
      },
    ];
    mount();
    const panel = await screen.findByTestId("income-coverage");
    expect(panel).toHaveTextContent("Не для всех обязательных статей указан факт");
    const headline = screen.getByRole("button", { name: /Покрытие обязательных расходов/ });
    expect(headline).toHaveTextContent("Не хватает 44 700 ₽/мес.");
    expect(headline).toHaveTextContent("За месяц 29,2% · Прогноз 35,0%");
    fireEvent.click(headline);
    const bars = within(
      screen.getByRole("group", { name: "Что покрывает пассивный доход" }),
    ).getAllByRole("button");
    expect(bars).toHaveLength(4);
    fireEvent.focus(bars[3]);
    const tip = screen.getByRole("tooltip");
    expect(tip).toHaveTextContent("За месяц · 29,2% · 17 500 ₽");
    expect(tip).toHaveTextContent("В среднем · 25,5% · 4 из 12 мес.");
    expect(tip).toHaveTextContent("Прогноз · 35,0%");
    fireEvent.focus(bars[0]);
    expect(screen.getByRole("tooltip")).toHaveTextContent("За месяц · — · нет данных");
    expect(screen.getByRole("tooltip")).toHaveTextContent("Расходы · Июль 2031 · 60 000 ₽");
  });

  it.each([false, null])(
    "distinguishes a diary's unknown classification from an explicit manual other (partial %s)",
    async (partial) => {
      const { mount, state, reads } = setup();
      state.summary.expense_report_partial = partial;
      state.budget = [
        { category: "Жильё", expense_type: "mandatory", planned: null, actual: money("10000.00") },
        { category: "Прочее", expense_type: "other", planned: null, actual: money("20000.00") },
      ];
      state.summary.coverage.mandatory_expenses = money("10000.00");
      state.summary.coverage.actual_average = money("10000.00");
      state.history.average.average = money("10000.00");
      state.summary.coverage.actual_mandatory_expense_coverage_pct = "100.00";
      mount();
      const card = await screen.findByTestId("income-coverage");
      const headline = screen.getByRole("button", { name: /Покрытие обязательных расходов/ });
      expect(card).toHaveTextContent("Учтено обязательных расходов10 000 ₽");
      expect(headline).toHaveTextContent("100,0%");
      expect(headline).not.toHaveTextContent("полностью");
      if (partial === false) {
        expect(headline).toHaveTextContent("Покрытие только по известной части");
        expect(card).toHaveTextContent("Полнота разметки неизвестна");
      } else {
        expect(headline).toHaveTextContent("Доход равен учтённым расходам");
        expect(card).not.toHaveTextContent("Полнота разметки неизвестна");
      }
      expect(reads.every((read) => read.startsWith("GET ") && !read.includes("diary"))).toBe(true);
    },
  );

  it.each([
    ["empty", [], false],
    ["only other", [{ ...budget[0], expense_type: "other" }], false],
    ["only planned", [{ ...budget[0], actual: null }], false],
    ["measured zero", [{ ...budget[0], actual: money("0.00") }], true],
    ["offset", [budget[0], { ...budget[1], actual: money("-48000.00") }], true],
  ] as [string, PlanVsActualRow[], boolean][])(
    "distinguishes missing mandatory facts from a measured zero in card and detail (%s)",
    async (_, rows, measured) => {
      const { mount, state } = setup();
      state.budget = rows;
      state.summary.coverage.mandatory_expenses = money("0.00");
      state.summary.coverage.warnings = [
        "Обязательные расходы равны нулю — покрытие не рассчитывается",
      ];
      mount();
      const card = await screen.findByTestId("income-coverage");
      const headline = screen.getByRole("button", { name: /Покрытие обязательных расходов/ });
      const value = measured ? "0 ₽" : "—";
      expect(card).toHaveTextContent(`База для всех периодов${value}`);
      expect(card).toHaveTextContent(`Учтено обязательных расходов${value}`);
      expect(headline).not.toHaveTextContent("%");
      if (measured) {
        expect(card).toHaveTextContent("Обязательные расходы равны нулю");
        expect(card).not.toHaveTextContent("не заполнены");
      } else {
        expect(headline).toHaveTextContent("Расходы не заполнены");
        expect(card).toHaveTextContent("Обязательные расходы не заполнены");
        expect(card).not.toHaveTextContent("равны нулю");
      }
    },
  );

  it("does not claim a measured zero or an empty budget when the expense read failed", async () => {
    const { mount, state } = setup();
    state.summary.coverage.mandatory_expenses = money("0.00");
    state.budgetError = true;
    mount();
    const card = await screen.findByTestId("income-coverage");
    expect(card).toHaveTextContent("Состав расходов не подтверждён");
    expect(card).toHaveTextContent("Учтено обязательных расходов—");
    expect(card).not.toHaveTextContent("не заполнены");
  });

  it("rejects a summary for a different snapshot while keeping the income series", async () => {
    const { mount, state } = setup();
    state.summary.month.snapshot_date = "2031-07-10";
    mount();
    expect(await screen.findByText("Покрытие расходов временно недоступно")).toBeVisible();
    expect(screen.queryByTestId("income-coverage")).toBeNull();
    expect(screen.getByRole("group", { name: "Состав дохода" })).toBeVisible();
  });

  it("keeps monthly coverage on a failed history read, including the latest month", async () => {
    const { mount, state } = setup();
    state.historyError = true;
    mount();
    const card = await screen.findByTestId("income-coverage");
    const headline = screen.getByRole("button", { name: /Покрытие обязательных расходов/ });
    expect(headline).toHaveTextContent("За месяц 29,2% · Прогноз 35,0%");
    expect(headline).toHaveTextContent("Нет данных для среднего");
    expect(card).toHaveTextContent("Чистый пассивный доход17 500 ₽");
    expect(card).not.toHaveTextContent("Проценты по вкладам");
    fireEvent.click(headline);
    const bars = within(
      screen.getByRole("group", { name: "Что покрывает пассивный доход" }),
    ).getAllByRole("button");
    fireEvent.focus(bars[3]);
    expect(screen.getByRole("tooltip")).toHaveTextContent("За месяц · 29,2% · 17 500 ₽");
    fireEvent.focus(bars[2]);
    expect(screen.getByRole("tooltip")).toHaveTextContent("За месяц · 26,0% · 15 600 ₽");
  });

  it.each(["snapshot", "amount"])(
    "keeps a monthly zero but omits sources with an inconsistent %s",
    async (mismatch) => {
      const { mount, state } = setup();
      state.history = makeUiV2PassiveHistory({ zero: true });
      state.total = incomeSeriesFixture(state.history);
      const selected = state.history.selected_report;
      if (!selected) throw new Error("Expected a selected report");
      if (mismatch === "snapshot") selected.snapshot_date = "2031-07-10";
      else selected.breakdown.total_net_passive_income = money("1.00");
      mount();
      const card = await screen.findByTestId("income-coverage");
      expect(card).toHaveTextContent("Чистый пассивный доход0 ₽");
      expect(card).not.toHaveTextContent("Проценты по вкладам");
      expect(
        screen.getByRole("button", { name: /Покрытие обязательных расходов/ }),
      ).toHaveTextContent("За месяц 0,0%");
    },
  );

  it("does not turn missing passive history into a deficit equal to all expenses", async () => {
    const { mount, state } = setup();
    state.history.average = {
      ...state.history.average,
      count_months: 0,
      months_used: [],
      configured_start_month: "2031-08",
      average: money("0.00"),
    };
    state.summary.coverage.actual_average = money("0.00");
    state.summary.coverage.actual_mandatory_expense_coverage_pct = "0.00";
    state.total.configured_start_month = "2031-08";
    for (const point of state.total.points) point.passive_actual = null;
    mount();
    await screen.findByTestId("income-coverage");
    const headline = screen.getByRole("button", { name: /Покрытие обязательных расходов/ });
    expect(headline).toHaveTextContent("Нет закрытой истории");
    expect(headline).not.toHaveTextContent(/Не хватает|полностью|0,0%/);
    expect(headline).toHaveTextContent("За месяц — · Прогноз 35,0%");
  });
});

it("keeps average-period and passive-income explanations behind help buttons", async () => {
  const user = userEvent.setup();
  const { mount, state } = setup();
  state.history.average.configured_start_month = "2031-04";
  mount();

  expect(await screen.findByTestId("income-average")).toHaveTextContent("15 300 ₽");
  expect(screen.queryByRole("tooltip")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Период среднего дохода" }));
  expect(screen.getByRole("tooltip")).toHaveTextContent("учёт с апреля 2031");
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Что входит в пассивный доход" }));
  expect(screen.getByRole("tooltip")).toHaveTextContent("возврат основной суммы сюда не входят");
});
