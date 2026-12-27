import { incomeSeriesFixture } from "../src/test/totalIncomeFixture";
import { payrollFixture } from "../src/test/monthSalaryTaxFixtures";
import fs from "node:fs";
import path from "node:path";

import { expect, type Page, type TestInfo, test } from "@playwright/test";

import type {
  CashFlowLadder,
  IncomePlanSummary,
  PlanVsActualRow,
  SavingAllocation,
} from "../src/api/types";
import { makeUiV2Goals, makeUiV2PassiveHistory, uiV2Months } from "../src/test/uiV2Fixtures";
import { fulfillMonthPlate } from "./visual-fixtures";

type IncomeScene = "normal" | "no-closed" | "first-closed" | "zero" | "partial";

test("ui-v2 income composition keeps separate rows at both edges @viewport-owned", async ({
  page,
}, info) => {
  const { errors, unexpected } = await installIncomeApi(page);
  const data = incomeSeriesFixture(makeUiV2PassiveHistory());
  const last = data.points[data.points.length - 1];
  last.salary_actual = { amount: "123456789012345.67", currency: "RUB" };
  last.total_actual = { amount: "123456789029845.67", currency: "RUB" };
  await page.route("**/api/analytics/total-income?*", (route) => route.fulfill({ json: data }));
  await page.goto("/v2/income?month=91");
  const chart = page.getByRole("group", { name: "Состав дохода" });
  const columns = chart.getByRole("button");
  const tip = chart.getByRole("tooltip");
  for (const theme of ["light", "dark"]) {
    if (theme === "dark") await page.getByRole("button", { name: "Тёмная тема" }).click();
    for (const width of [1280, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(() => {
        document.documentElement.style.zoom = "1.25";
      });
      await page.mouse.move(0, 0);
      await columns.first().hover();
      await expect(tip.locator("dt")).toHaveText(["Зарплата", "Премия", "Пассивный доход"]);
      await expect(tip.locator("dd").nth(1)).toHaveText("0 ₽");
      await expect(tip).toBeInViewport({ ratio: 1 });
      await columns.first().press("End");
      await expect(columns.last()).toBeFocused();
      await expect(tip.locator("dd").first()).toHaveText("123 456 789 012 345,67 ₽");
      expect(
        await tip.evaluate((node) => {
          const box = node.getBoundingClientRect();
          const rows = [...node.querySelectorAll("dd")].map((value) =>
            value.getBoundingClientRect(),
          );
          return (
            box.left >= 0 &&
            box.right <= innerWidth &&
            node.scrollWidth <= node.clientWidth &&
            rows.every(
              (row, index) =>
                row.right === rows[0].right && (!index || row.top > rows[index - 1].bottom),
            )
          );
        }),
      ).toBe(true);
      await chart.screenshot({ path: info.outputPath(`income-composition-${width}-${theme}.png`) });
      await page.keyboard.press("Escape");
      await expect(tip).toHaveCount(0);
    }
  }
  expect(errors).toEqual([]);
  expect(unexpected).toEqual([]);
});

test("ui-v2 income: distinguish salary estimates and monthly bonus by keyboard @viewport-owned", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1024, height: 682 });
  await installIncomeApi(page);
  const data = incomeSeriesFixture(makeUiV2PassiveHistory());
  data.windows.rolling_12.bonus_smoothed_monthly = { amount: "2000.00", currency: "RUB" };
  await page.route("**/api/analytics/total-income?*", (route) => route.fulfill({ json: data }));
  await page.goto("/v2/income");
  await page.getByText(/Как рассчитан средний доход/).click();
  const section = page.getByTestId("total-income-section");
  await expect(section.getByText("Зарплата · факт")).toBeVisible();
  await expect(section.getByText("Зарплата · оценка")).toBeVisible();
  await expect(section.getByTestId("total-income-bonus-legend")).toHaveCount(0);
  await section.getByRole("button", { name: "12 мес", exact: true }).press("Enter");
  await expect(section.getByTestId("total-income-bonus-legend")).toBeVisible();
  await section.getByTestId("total-income-month-88").focus();
  const tip = section.getByRole("tooltip");
  await expect(tip).toContainText("Зарплата · оценка");
  await expect(tip).toContainText("Премия в пересчёте на месяц");
  await page.keyboard.press("ArrowRight");
  await expect(tip).toContainText("Зарплата · факт");
  await page.keyboard.press("Enter");
  const detail = page.getByRole("dialog", { name: "Весь доход" });
  await expect(detail).toContainText("Зарплата · факт");
  await expect(detail).toContainText("Премия в пересчёте на месяц");
  await page.keyboard.press("Escape");
  await expect(detail).toBeHidden();
  await section.screenshot({ path: testInfo.outputPath("income-keyboard.png") });
  await page.keyboard.press("Escape");
  await expect(tip).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
    true,
  );
});

test("ui-v2 total income desktop and narrow laptop @viewport-owned", async ({ page }, testInfo) => {
  const evidence = await installIncomeApi(page);
  await page.goto("/v2/income");
  await page.getByText(/Как рассчитан средний доход/).click();
  const section = page.getByTestId("total-income-section");
  await expect(section.getByRole("strong").filter({ hasText: /^115\s300\s₽$/ })).toBeVisible();
  await expect(section.getByText("за 4 из 12 мес", { exact: true })).toHaveCount(2);
  await expect(section.getByTestId("total-income-month-88")).toHaveAttribute(
    "data-estimate",
    "true",
  );
  await expect(section.getByTestId("total-income-bonus-legend")).toHaveCount(0);
  for (const width of [1440, 1280, 1024]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(section.getByRole("button", { name: "Календарный год" })).toBeVisible();
    await expect(section.getByRole("button", { name: "Всё", exact: true })).toBeVisible();
    await expect(section.getByTestId("total-income-warnings")).toBeVisible();
    expect(
      await section.evaluate((element) => element.getBoundingClientRect().right <= innerWidth + 1),
    ).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
      true,
    );
    await section.screenshot({ path: testInfo.outputPath(`total-income-${width}.png`) });
  }
  await section.getByRole("button", { name: "12 мес", exact: true }).click();
  await expect(section.getByRole("button", { name: "12 мес", exact: true })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("a slow successful income read stays in loading state", async ({ page }) => {
  await installIncomeApi(page);
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(
    /\/api\/(analytics\/(total-income|passive-income)|months\/91\/income-plan-overview|planned-budget\/comparison|savings)(\?|$)/,
    async (route) => {
      await pending;
      await route.fallback();
    },
  );
  await page.goto("/v2/income?month=91");
  try {
    await expect(page.getByText("Загружаем ближайшие выплаты…")).toBeVisible();
    await expect(page.getByText("Проверяем покрытие расходов…")).toBeVisible();
    await expect(page.getByText(/временно недоступн/)).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Повторить" })).toHaveCount(0);
  } finally {
    release();
  }
  await expect(page.getByTestId("income-upcoming-passive")).toBeVisible();
  await expect(page.getByTestId("income-coverage")).toBeVisible();
  await expect(page.getByTestId("income-average")).toBeVisible();
  await expect(page.getByText(/временно недоступн/)).toHaveCount(0);
});

test("ui-v2 total income retry recovers without showing stale values", async ({ page }) => {
  await installIncomeApi(page);
  let failed = true;
  await page.route("**/api/analytics/total-income?*", async (route) => {
    await route.fulfill({
      status: failed ? 503 : 200,
      json: failed
        ? { error: { code: "unavailable", message: "Synthetic" } }
        : incomeSeriesFixture(makeUiV2PassiveHistory()),
    });
  });
  await page.goto("/v2/income");
  await expect(page.getByTestId("income-average")).toBeVisible();
  await expect(page.getByTestId("total-income-section")).toHaveCount(0);
  const retry = page.getByRole("button", { name: "Повторить", exact: true });
  await expect(retry).toBeVisible();
  failed = false;
  await retry.click();
  await page.getByText(/Как рассчитан средний доход/).click();
  await expect(page.getByTestId("total-income-section")).toBeVisible();
});

test("ui-v2 Income fits desktop widths and zoom @viewport-owned", async ({ page }, testInfo) => {
  await installIncomeApi(page);
  await page.goto("/v2/income?month=91");
  await expect(page.getByTestId("income-average")).toBeVisible();
  for (const width of [1024, 1280, 1440, 1920]) {
    for (const zoom of width === 1024 ? [1] : [1, 1.25]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate((value) => {
        document.documentElement.style.zoom = String(value);
      }, zoom);
      await assertBounded(page);
      const tabs = page.getByRole("navigation", { name: "Разделы дохода и планов" });
      await expect(tabs.getByRole("link")).toHaveCount(5);
      for (const link of await tabs.getByRole("link").all()) {
        await expect(link).toHaveAttribute("href", /[?&]month=91(?:&|$)/);
      }
      for (const table of await page.getByRole("table").all()) {
        expect(
          await table.evaluate((element) => element.scrollWidth <= element.clientWidth + 1),
        ).toBe(true);
      }
      const overlaps = await page.locator('[data-testid^="income-event-"]').evaluateAll((rows) =>
        rows.flatMap((row) => {
          const children = Array.from(row.children).map((child) => child.getBoundingClientRect());
          const problems: string[] = [];
          for (let a = 0; a < children.length; a++)
            for (let b = a + 1; b < children.length; b++) {
              const x = children[a],
                y = children[b];
              if (
                x.left < y.right - 1 &&
                x.right > y.left + 1 &&
                x.top < y.bottom - 1 &&
                x.bottom > y.top + 1
              )
                problems.push(row.textContent ?? "");
            }
          return problems;
        }),
      );
      expect(overlaps).toEqual([]);
      await page.screenshot({
        path: testInfo.outputPath(`income-${width}-${zoom}.png`),
        fullPage: true,
      });
    }
  }
});

const money = (amount: string) => ({ amount, currency: "RUB" });

function makeSummary({ zero = false }: { zero?: boolean } = {}): IncomePlanSummary {
  const amount = (value: string) => money(zero ? "0.00" : value);
  return {
    month: { ...uiV2Months[0], status: "closed" },
    forecast_version: "v1",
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
  const passive = money(zero ? "0.00" : "8500.00");
  const principal = money(zero ? "0.00" : "100000.00");
  const coupon = {
    source_kind: "provider" as const,
    source_id: 701,
    expected_date: "2031-08-14",
    flow_type: "income",
    component: "coupon" as const,
    account_id: 3,
    account_name: "Синтетический брокерский счёт",
    instrument_id: 11,
    instrument_name: "Синтетическая облигация",
    expected_net_amount: passive,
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
    ...coupon,
    source_id: 702,
    component: "redemption_principal" as const,
    expected_net_amount: principal,
  };
  const month = {
    year: 2031,
    month: 8,
    coupon: passive,
    dividend: money("0.00"),
    deposit_interest: money("0.00"),
    other_capital_income: money("0.00"),
    redemption_principal: principal,
    passive_income: passive,
    total_cash_flow: money(zero ? "0.00" : "108500.00"),
    is_approximate: false,
    items: [coupon, redemption],
  };
  return {
    as_of_date: "2031-07-31",
    forecast_version: "v1",
    months: [month],
    upcoming_14_days: {
      days: 14,
      from_date: "2031-08-01",
      to_date: "2031-08-15",
      passive_income: passive,
      redemption_principal: money("0.00"),
      total_cash_flow: passive,
      items: [coupon],
    },
    upcoming_30_days: {
      days: 30,
      from_date: "2031-08-01",
      to_date: "2031-08-31",
      passive_income: passive,
      redemption_principal: principal,
      total_cash_flow: money(zero ? "0.00" : "108500.00"),
      items: [coupon, redemption],
    },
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
  { category: "Подарки", expense_type: "discretionary", planned: money("0.00"), actual: null },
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

async function installIncomeApi(page: Page, scene: IncomeScene = "normal") {
  const firstClosed = scene === "first-closed";
  const zero = scene === "zero";
  const state = {
    summary: makeSummary({ zero }),
    history: makeUiV2PassiveHistory({ firstClosed, zero }),
    ladder: makeLadder(zero),
    goals: makeUiV2Goals({ firstClosed, zero }),
    ladderError: scene === "partial",
    budgetError: scene === "partial",
  };
  if (zero) {
    for (const point of state.history.points) point.passive_income_actual.amount = "0.00";
    state.history.average.average.amount = "0.00";
    state.history.selected_report?.breakdown &&
      Object.values(state.history.selected_report.breakdown).forEach((value) => {
        value.amount = "0.00";
      });
  }
  const unexpected: string[] = [];
  const reads: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (!["127.0.0.1", "localhost"].includes(url.hostname)) {
      unexpected.push(`external: ${url.origin}`);
    }
  });
  await page.route("**/api/**", async (route) => {
    if (await fulfillMonthPlate(route)) return;
    const request = route.request();
    const url = new URL(request.url());
    if (!url.pathname.startsWith("/api/")) {
      await route.continue();
      return;
    }
    reads.push(`${request.method()} ${url.pathname}${url.search}`);
    if (request.method() !== "GET") {
      unexpected.push(`${request.method()} ${url.pathname}`);
      await route.abort();
      return;
    }
    let json: unknown;
    let status = 200;
    if (url.pathname === "/api/months") {
      json =
        scene === "no-closed"
          ? [uiV2Months[1]]
          : scene === "first-closed"
            ? [uiV2Months[0], uiV2Months[1]]
            : uiV2Months;
    } else if (url.pathname.startsWith("/api/incomes/payroll/")) {
      json = payrollFixture(Number(url.pathname.split("/").at(-1)));
    } else if (url.pathname === "/api/months/91/income-plan-overview") {
      expect(url.searchParams.get("forecast_version")).toBe("v1");
      json = { summary: state.summary, ladder: state.ladder };
      status = state.ladderError ? 503 : 200;
    } else if (url.pathname === "/api/months/91/income-plan-summary") {
      expect(url.searchParams.get("forecast_version")).toBe("v1");
      json = state.summary;
    } else if (url.pathname === "/api/analytics/total-income") {
      json = incomeSeriesFixture(state.history);
    } else if (url.pathname === "/api/analytics/passive-income") {
      json = state.history;
    } else if (url.pathname === "/api/months/91/cash-flow-ladder") {
      expect(url.searchParams.get("forecast_version")).toBe("v1");
      json = state.ladder;
      status = state.ladderError ? 503 : 200;
    } else if (url.pathname === "/api/goals/summary") {
      expect(url.searchParams.get("reporting_month_id")).toBe("91");
      expect(url.searchParams.get("forecast_version")).toBe("v1");
      json = state.goals;
    } else if (url.pathname === "/api/planned-budget/comparison") {
      json = budget;
      status = state.budgetError ? 503 : 200;
    } else if (url.pathname === "/api/savings") {
      json = savings;
    } else {
      unexpected.push(`${request.method()} ${url.pathname}`);
      status = 404;
      json = { error: { code: "synthetic_missing", message: "Missing fixture", details: [] } };
    }
    await route.fulfill({
      status,
      json:
        status === 200
          ? json
          : { error: { code: "synthetic_error", message: "Synthetic failure", details: [] } },
    });
  });
  return { errors, reads, unexpected, state };
}

async function assertBounded(page: Page) {
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
  ).toBe(true);
  const clipped = await page.locator("#v2-main button, #v2-main a").evaluateAll((elements) =>
    elements
      .filter((element) => {
        const rect = element.getBoundingClientRect();
        return rect.width > 0 && (rect.left < -1 || rect.right > innerWidth + 1);
      })
      .map((element) => element.textContent),
  );
  expect(clipped).toEqual([]);
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
}

async function capture(page: Page, testInfo: TestInfo, name: string) {
  const dir = path.resolve(".visual-audit", testInfo.project.name);
  fs.mkdirSync(dir, { recursive: true });
  await page.screenshot({
    path: path.join(dir, `${name}.png`),
    fullPage: true,
    animations: "disabled",
  });
}

test("ui-v2 Income and plans desktop: passive figures, bars, ladder and planning stay bounded", async ({
  page,
}, testInfo) => {
  const evidence = await installIncomeApi(page);
  await page.goto("/v2/income");
  expect(evidence.errors, evidence.errors.join(" | ")).toEqual([]);
  await expect(page.getByRole("heading", { level: 1, name: "Доходы" })).toBeVisible();
  const figures = page.getByRole("region", { name: "Главные показатели дохода" });
  await expect(figures.getByRole("button", { name: /Доход в месяц/ })).toContainText(
    "Среднее за 4 из 12 мес.",
  );
  await expect(page.getByTestId("income-selected-actual")).toHaveText("17 500 ₽");
  await expect(page.getByTestId("income-average")).toHaveText("15 300 ₽");
  await expect(page.getByTestId("income-forecast")).toHaveCount(0);
  await expect(page.getByTestId("income-upcoming-passive")).toHaveText("≈ 8 500 ₽");
  await expect(page.getByText("100 000 ₽ · не доход", { exact: false }).first()).toBeVisible();
  await expect(page.getByTestId("income-history-panel")).toContainText("Купоны");
  const bars = page.locator('button[data-testid^="income-history-"]');
  await expect(bars).toHaveCount(4);
  for (const [index, name] of [
    /^Февраль\s2031:/,
    /^Апрель\s2031:/,
    /^Май\s2031:/,
    /^Июль\s2031:/,
  ].entries())
    await expect(bars.nth(index)).toHaveAccessibleName(name);
  await expect(page.getByRole("option", { name: /Август/ })).toHaveCount(0);
  const reportSelect = page.getByRole("combobox", {
    name: "Отчёт для разбивки фактического дохода",
  });
  await reportSelect.evaluate((element) => {
    if (element instanceof HTMLElement) element.focus({ focusVisible: true });
  });
  await expect(reportSelect).toBeFocused();
  await expect
    .poll(() => reportSelect.evaluate((element) => getComputedStyle(element).outlineStyle))
    .not.toBe("none");
  const newestHistory = page.getByTestId("income-history-91");
  await newestHistory.focus();
  await expect(newestHistory).toBeFocused();
  await expect
    .poll(() => newestHistory.evaluate((element) => getComputedStyle(element).outlineStyle))
    .not.toBe("none");
  await expect(page.getByTestId("income-goals-panel")).toHaveCount(0);
  const plan = page.getByTestId("income-plan-panel");
  const planRow = (category: string) =>
    plan.getByRole("row").filter({ has: page.getByRole("rowheader", { name: category }) });
  await expect(planRow("Жильё").getByRole("cell")).toHaveText(["48 000 ₽", "50 000 ₽"]);
  await expect(planRow("Связь").getByRole("cell")).toHaveText(["3 000 ₽", "—"]);
  await expect(planRow("Подарки").getByRole("cell")).toHaveText(["—", "0 ₽"]);
  await expect(plan).not.toContainText("Не задано");
  const planOverlaps = await plan.locator("tr, li").evaluateAll((rows) => {
    const boxes = rows.map((row) => {
      const rect = row.getBoundingClientRect();
      const amount = row.querySelector("strong, td:last-child")?.getBoundingClientRect();
      return {
        top: rect.top,
        bottom: rect.bottom,
        left: rect.left,
        right: rect.right,
        amountRight: amount?.right ?? rect.right,
        amountBottom: amount?.bottom ?? rect.bottom,
        text: row.textContent ?? "",
      };
    });
    return boxes.flatMap((box, index) => {
      const problems: string[] = [];
      if (box.amountRight > box.right + 1 || box.amountBottom > box.bottom + 1) {
        problems.push(`overflow:${box.text}`);
      }
      // Plan rows and savings rows must not cross each other. Only actual
      // two-dimensional intersections are overlaps, regardless of DOM order.
      for (const previous of boxes.slice(0, index)) {
        if (
          box.left < previous.right - 1 &&
          box.right > previous.left + 1 &&
          box.top < previous.bottom - 1 &&
          box.bottom > previous.top + 1
        ) {
          problems.push(`overlap:${previous.text} / ${box.text}`);
        }
      }
      return problems;
    });
  });
  expect(planOverlaps).toEqual([]);
  await expect(page.getByRole("group", { name: "Окно ожидаемых выплат" })).toHaveAttribute(
    "aria-controls",
    "income-ladder-content",
  );
  await expect(
    page
      .getByTestId("income-window-30")
      .getByTestId("income-event-provider-701")
      .locator(":scope > *"),
  ).toHaveCount(3);
  expect(
    await page
      .locator('[data-testid$="-panel"]')
      .evaluateAll((panels) => panels.map((panel) => panel.getAttribute("data-testid"))),
  ).toEqual(["income-ladder-panel", "income-history-panel", "income-plan-panel"]);
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-income-desktop");
  expect(evidence.reads.every((read) => read.startsWith("GET "))).toBe(true);
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

for (const scene of ["no-closed", "first-closed", "zero", "partial"] as const) {
  test(`ui-v2 Income and plans state ${scene}: honest partial result`, async ({
    page,
  }, testInfo) => {
    test.skip(testInfo.project.name !== "1440x900", "State evidence captured once");
    const evidence = await installIncomeApi(page, scene);
    await page.goto("/v2/income");
    if (scene === "no-closed") {
      await expect(page.getByRole("heading", { name: "Закрой первый отчёт" })).toBeVisible();
      await expect(page.getByTestId("income-average")).toHaveCount(0);
    } else {
      await expect(page.getByTestId("income-average")).toBeVisible();
      if (scene === "first-closed") {
        await expect(page.locator('button[data-testid^="income-history-"]')).toHaveCount(1);
      }
      if (scene === "zero") {
        await expect(page.getByTestId("income-average")).toHaveText("0 ₽");
        await expect(page.getByTestId("income-upcoming-passive")).toHaveText("≈ 0 ₽");
      }
      if (scene === "partial") {
        await expect(page.getByTestId("income-ladder-panel")).toContainText(
          "Данные временно недоступны",
        );
        await expect(page.getByTestId("income-average")).toHaveText("15 300 ₽");
      }
    }
    await assertBounded(page);
    await capture(page, testInfo, `ui-v2-income-${scene}`);
    expect(evidence.unexpected).toEqual([]);
    expect(evidence.errors).toEqual([]);
  });
}

test("ui-v2 deposit period forecast and table @viewport-owned", async ({ page }, testInfo) => {
  const evidence = await installIncomeApi(page);
  evidence.state.ladder.upcoming_30_days = {
    ...evidence.state.ladder.upcoming_30_days,
    deposit_interest_estimate: money("1234.56"),
    forecast_passive_income: money("9734.56"),
    forecast_total_cash_flow: money("109734.56"),
    deposit_estimates: [
      {
        deposit_id: 101,
        included_in_forecast: true,
        name: "Синтетический накопительный вклад с длинным названием",
        account_name: "Банк",
        amount: money("1234.56"),
      },
      {
        deposit_id: 102,
        included_in_forecast: false,
        name: "Синтетический вклад с известными процентами",
        account_name: "Другой банк",
        amount: money("900.00"),
      },
    ],
  };
  await page.goto("/v2/income");
  await expect(page.getByTestId("income-upcoming-passive")).toHaveText("≈ 9 735 ₽");
  const deposits = page.getByLabel("Ожидаемые проценты по вкладам");
  await expect(deposits).not.toHaveAttribute("open");
  await deposits.locator(":scope > summary").click();
  await expect(deposits.getByRole("row")).toHaveCount(3);
  await expect(deposits).toContainText("дата выплаты неизвестна");
  await expect(deposits).toContainText("В общий прогноз не добавлено");
  await page.getByRole("button", { name: "14 дней" }).click();
  await expect(page.getByTestId("income-window-14")).toBeVisible();
  await expect(deposits).toHaveCount(0);
  await expect(page.getByTestId("income-upcoming-passive")).toHaveText("≈ 8 500 ₽");
  await expect(page.getByRole("link", { name: "Все выплаты →" })).toHaveAttribute(
    "href",
    "/v2/data/payouts?month=91&payoutRange=14&payoutStart=today",
  );
  await assertBounded(page);
  await capture(page, testInfo, "deposit-period-forecast");
  expect(evidence.errors).toEqual([]);
  expect(evidence.unexpected).toEqual([]);
});
