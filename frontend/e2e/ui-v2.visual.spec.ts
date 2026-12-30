import { totalIncomeFixture } from "../src/test/totalIncomeFixture";
import { homeSpendingFixture } from "../src/test/homeSpendingFixture";
import fs from "node:fs";
import path from "node:path";
import { expect, type Page, type Route, type TestInfo, test } from "@playwright/test";
import type { BrokerMonthReadback } from "../src/api/brokerMonths";
import type { MonthCloseWorkflow } from "../src/api/monthCloseWorkflow";
import { makeCapitalDraft } from "../src/test/capitalDraftFixtures";
import { investmentResultsFixture, mixedWithArchive } from "../src/test/investmentResultsFixture";
import { returnsDiagnosticsFixture } from "../src/test/returnsDiagnosticsFixture";
import {
  homeSummaryFixture,
  instrumentCardFixture,
  instrumentReferenceFixture,
  overallFixture,
} from "../src/ui-v2/returns/overallFixtures";

import {
  makeUiV2ArchiveHistory,
  makeUiV2CapitalHistory,
  makeUiV2Cash,
  makeUiV2Comparison,
  makeUiV2Dashboard,
  makeUiV2Debts,
  makeUiV2Deposits,
  makeUiV2Goals,
  makeUiV2LongHistory,
  makeUiV2PassiveHistory,
  makeUiV2Performance,
  makeUiV2Positions,
  makeUiV2Properties,
  makeUiV2RiskAllocation,
  makeUiV2Workflow,
  uiV2Accounts,
  uiV2ArchiveMonths,
  uiV2CapitalMonthId,
  uiV2CapitalPreviousMonthId,
  uiV2Instruments,
  uiV2LongHistoryFirstMonthId,
  uiV2Months,
} from "../src/test/uiV2Fixtures";
import { fulfillMonthPlate, syntheticApiResponse } from "./visual-fixtures";
import { payrollFixture } from "../src/test/monthSalaryTaxFixtures";

async function fulfillSalaryRead(route: import("@playwright/test").Route) {
  const url = new URL(route.request().url());
  const payroll = url.pathname.match(/^\/api\/incomes\/payroll\/(\d+)$/);
  if (route.request().method() !== "GET") return false;
  if (payroll) {
    await route.fulfill({ json: payrollFixture(Number(payroll[1])) });
    return true;
  }
  return false;
}

type Scene = "normal" | "no-closed" | "first-closed" | "zero" | "passive-error" | "coverage";

async function fulfillCurrentMonth(
  route: Route,
  month: MonthCloseWorkflow["month"] = uiV2Months[1],
) {
  if (new URL(route.request().url()).pathname !== "/api/months/working-status") return false;
  await route.fulfill({ json: { month, completed_steps: 4, total_steps: 9 } });
  return true;
}

async function installApi(page: Page, scene: Scene = "normal") {
  const firstClosed = scene === "first-closed";
  const zero = scene === "zero";
  const state = {
    passiveError: scene === "passive-error",
    resultsError: false,
    months: structuredClone(uiV2Months),
    income: totalIncomeFixture(),
    spending: homeSpendingFixture(),
    workflowError: false,
    comparison: makeUiV2Comparison({ firstClosed, zero }),
    capital: makeUiV2CapitalHistory({ firstClosed, zero }),
    passive: makeUiV2PassiveHistory({ firstClosed, zero }),
    goals: makeUiV2Goals({ firstClosed, zero }),
    overall: overallFixture(),
  };
  if (scene === "coverage" && state.comparison.current) {
    state.comparison.current.portfolio_source_coverage = {
      status: "partial",
      reason_codes: ["active_account_snapshot_missing"],
      missing_account_ids: [2],
    };
    state.comparison.liquid_capital_net_delta_coverage = {
      status: "partial",
      reason_codes: ["active_account_snapshot_missing"],
      missing_account_ids: [],
    };
  }
  const unexpected: string[] = [];
  const reads: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (!["127.0.0.1", "localhost"].includes(url.hostname))
      unexpected.push(`external: ${url.origin}`);
  });
  await page.route("**/api/**", async (route) => {
    if (await fulfillCurrentMonth(route, state.months[1])) return;
    if (await fulfillSalaryRead(route)) return;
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
            : state.months;
    } else if (url.pathname === "/api/analytics/closed-report-comparison") {
      json = state.comparison;
    } else if (url.pathname === "/api/analytics/capital-composition") {
      json = state.capital;
    } else if (url.pathname === "/api/analytics/total-income") {
      const income = structuredClone(state.income);
      if (firstClosed) {
        income.points = income.points.slice(-1);
        Object.assign(income.windows.rolling_12, { months_observed: 1, passive_months: 1 });
      }
      if (zero)
        for (const point of income.points) {
          point.passive_actual = { amount: "0.00", currency: "RUB" };
          point.total_actual = point.salary_actual;
        }
      json = income;
      status = state.passiveError ? 503 : 200;
    } else if (url.pathname === "/api/returns/investment-results") {
      json = syntheticApiResponse(url, "GET")?.json;
      status = state.resultsError ? 503 : 200;
    } else if (url.pathname.startsWith("/api/spending/months/")) {
      json = state.spending;
    } else if (url.pathname === "/api/analytics/passive-income") {
      json = state.passive;
      status = state.passiveError ? 503 : 200;
    } else if (url.pathname === "/api/goals/summary") {
      json = state.goals;
    } else if (url.pathname === "/api/returns/home-summary") {
      json = homeSummaryFixture(state.overall);
    } else if (url.pathname === "/api/returns/overall") {
      json = state.overall;
    } else if (returnsDiagnosticsFixture(url)) {
      json = returnsDiagnosticsFixture(url);
    } else if (url.pathname === "/api/accounts") {
      json = uiV2Accounts;
    } else if (url.pathname === "/api/months/12/close-workflow") {
      json = { ...makeUiV2Workflow(), month: state.months[1] };
      status = state.workflowError ? 503 : 200;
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
  return { errors, reads, state, unexpected };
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

test("ui-v2 total income Home row and link @viewport-owned", async ({ page }, testInfo) => {
  const evidence = await installApi(page);
  await page.goto("/v2");
  const row = page.getByRole("button", { name: /Доход в месяц/ });
  await expect(row).toContainText("120 000 ₽");
  await expect(row).toContainText("16,7% пассивного");
  for (const width of [1440, 1280, 1024]) {
    await page.setViewportSize({ width, height: 1200 });
    await row.scrollIntoViewIfNeeded();
    await row.screenshot({ path: testInfo.outputPath(`total-income-home-${width}.png`) });
    expect(await row.evaluate((element) => element.scrollWidth <= element.clientWidth + 1)).toBe(
      true,
    );
  }
  await row.click();
  await expect(page.getByRole("link", { name: /Доходы и покрытие расходов/ })).toHaveAttribute(
    "href",
    "/v2/income?month=91",
  );
  expect(evidence.reads.every((read) => read.startsWith("GET "))).toBe(true);
});

async function capture(page: Page, testInfo: TestInfo, name: string) {
  const dir = path.resolve(".visual-audit", testInfo.project.name);
  fs.mkdirSync(dir, { recursive: true });
  await page.screenshot({
    path: path.join(dir, `${name}.png`),
    fullPage: true,
    animations: "disabled",
  });
}

test("ui-v2 mobile Home, Returns and Month fit with reachable navigation @viewport-owned", async ({
  page,
}, testInfo) => {
  for (const width of [375, 430, 800]) {
    await page.setViewportSize({ width, height: 812 });
    for (const route of ["/v2", "/v2/returns", "/v2/close?month=12"]) {
      await page.unrouteAll({ behavior: "wait" });
      const evidence = route.includes("close")
        ? await installCloseApi(page)
        : await installApi(page);
      await page.goto(route === "/v2/returns" ? "/v2/returns?view=overview" : route);
      await expect(page.locator('#v2-main[aria-busy="false"]')).toBeVisible();
      await expect(page.getByRole("link", { name: /Рабочий месяц:/ })).toBeVisible();
      const bar = page
        .getByRole("complementary")
        .filter({ has: page.getByRole("navigation", { name: "Основная навигация" }) });
      await expect(bar.getByRole("link", { name: "Все месяцы →" })).toBeInViewport();
      await expect(bar.getByRole("button", { name: "Обновить", exact: true })).toBeInViewport();
      await expect(bar.getByRole("button", { name: "Тёмная тема" })).toBeInViewport();
      const nav = page.getByRole("navigation", { name: "Основная навигация", exact: true });
      await expect(nav.getByRole("link")).toHaveCount(5);
      await expect(nav.getByRole("link", { name: "Расходы" })).toHaveAttribute(
        "href",
        "/v2/spending",
      );
      expect(await nav.evaluate((el) => getComputedStyle(el).position)).toBe("fixed");
      expect(await nav.evaluate((el) => el.getBoundingClientRect().bottom)).toBe(812);
      expect(await page.locator("aside").evaluate((el) => el.getBoundingClientRect().height)).toBe(
        48,
      );
      expect(
        await page.locator("main").evaluate((el) => el.getBoundingClientRect().top),
      ).toBeLessThanOrEqual(60);
      if (route === "/v2") await expect(page.locator(".recharts-surface").first()).toBeVisible();
      if (route === "/v2/returns") {
        const table = page.getByRole("table", { name: "Все бумаги", exact: true });
        await expect(table).toBeVisible();
        if (width <= 550) {
          expect(
            await table
              .locator("tbody tr")
              .first()
              .evaluate((el) => getComputedStyle(el).display),
          ).toBe("grid");
          await table.getByRole("button", { name: "Результат, ₽", exact: true }).click();
          await expect(page).toHaveURL(/sort=pnl-desc/);
        }
      }
      if (route.includes("close"))
        await expect(
          page.getByRole("navigation", { name: "Разделы месяца", exact: true }),
        ).toBeVisible();
      await assertBounded(page);
      // All five destinations and the month entry remain inside the viewport.
      for (const link of await nav.getByRole("link").all()) {
        const rect = await link.boundingBox();
        expect(rect!.x).toBeGreaterThanOrEqual(0);
        expect(rect!.x + rect!.width).toBeLessThanOrEqual(width);
      }
      await capture(
        page,
        testInfo,
        `ui-v2-mobile-${route.includes("close") ? "month" : route.endsWith("returns") ? "returns" : "home"}-${width}`,
      );
      expect(evidence.unexpected).toEqual([]);
      expect(evidence.errors).toEqual([]);
    }
  }
});

for (const route of ["/v2", "/v2/capital"]) {
  test(`ui-v2 charts use CSS pixels at desktop zoom: ${route} @viewport-owned`, async ({
    page,
  }, testInfo) => {
    const evidence = route === "/v2" ? await installApi(page) : await installCapitalApi(page);
    await page.goto(route);
    await expect(page.locator(".recharts-surface").first()).toBeVisible();
    for (const width of [1024, 1280, 1440, 1920]) {
      await page.setViewportSize({ width, height: 900 });
      for (const zoom of [1, 1.25]) {
        await page.evaluate((scale) => {
          document.documentElement.style.zoom = String(scale);
        }, zoom);
        await expect
          .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), {
            message: `${route} fits ${width}px at CSS zoom ${zoom}`,
          })
          .toBe(true);
        // Also prove that the SVG fits its container, rather than merely clipping overflow.
        await expect
          .poll(() =>
            page.locator(".recharts-responsive-container").evaluateAll((containers) =>
              containers.every((container) => {
                const svg = container.querySelector("svg.recharts-surface");
                return (
                  !svg ||
                  Number(svg.getAttribute("width")) <= container.parentElement!.clientWidth + 1
                );
              }),
            ),
          )
          .toBe(true);
      }
    }
    await capture(page, testInfo, route === "/v2" ? "home-chart-zoom125" : "capital-chart-zoom125");
    expect(evidence.errors).toEqual([]);
    expect(evidence.unexpected).toEqual([]);
  });
}

test("ui-v2 Home Returns: ranking and charts fit desktop zoom @viewport-owned", async ({
  page,
}, testInfo) => {
  const evidence = await installApi(page);
  await page.goto("/v2");
  const panel = page.getByRole("region", { name: "Результат инвестиций" });
  await panel.scrollIntoViewIfNeeded();
  await expect(panel).toContainText("+12 600 ₽");
  await expect(panel.getByRole("listitem")).toHaveCount(4);
  await expect(panel.getByRole("link", { name: "Все в портфеле →" })).toHaveAttribute(
    "href",
    "/v2/returns?view=results&month=91&months=1",
  );
  for (const width of [1024, 1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    for (const zoom of [1, 1.25]) {
      await page.evaluate((scale) => {
        document.documentElement.style.zoom = String(scale);
      }, zoom);
      // Wait for ResizeObserver/Recharts to settle at the new scale.
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      await assertBounded(page);
    }
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  await capture(page, testInfo, "ui-v2-home-returns-zoom125");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Home desktop: closed financial picture and draft CTA stay bounded", async ({
  page,
}, testInfo) => {
  const evidence = await installApi(page);
  await page.goto("/v2");
  await expect(page.getByRole("heading", { name: "Обзор" })).toBeVisible();
  await expect(page.getByTestId("v2-capital")).toHaveText("2 803 900 ₽");
  await expect(page.getByTestId("v2-draft-action")).toHaveAttribute(
    "href",
    "/v2/close?month=12&step=market_quotes",
  );
  const hero = page.getByRole("region", { name: "Главные показатели" });
  await expect(hero.getByTestId("v2-capital")).toBeVisible();
  await expect(hero.getByText("Обязательства")).toHaveCount(0);
  await expect(
    page.getByRole("group", { name: "Период графика" }).getByRole("button", { name: "12 месяцев" }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("v2-capital-history")).toHaveAttribute("data-point-count", "4");
  await expect(page.getByTestId("v2-capital-history")).toHaveAttribute("data-gap-count", "2");
  await expect(page.getByTestId("v2-passive-average")).toContainText("20 000 ₽");
  await expect(page.getByTestId("v2-capital-change")).toHaveText("+42 600 ₽");
  await expect(page.getByTestId("v2-capital-change")).toHaveAccessibleDescription("к маю");
  await expect(page.getByRole("button", { name: /Разбор изменения капитала/ })).toBeVisible();
  await expect(page.getByRole("link", { name: "Все месяцы →" })).toHaveAttribute(
    "href",
    "/v2/reports",
  );
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-home-desktop");
  expect(evidence.reads.every((read) => read.startsWith("GET "))).toBe(true);
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Home investment example and separate cash flow @viewport-owned", async ({
  page,
}, testInfo) => {
  const evidence = await installApi(page);
  const { state } = evidence;
  const { comparison, capital, income } = state;
  const rub = (amount: string) => ({ amount, currency: "RUB" });
  const zero = { amount: rub("0.00"), known_subtotal: rub("0.00"), items: [], reason_codes: [] };
  const dates = ["2031-08-31", "2031-09-30", "2031-10-31", "2031-11-30"];
  for (const [index, date] of dates.entries()) {
    const month = 8 + index;
    const identity = { month, reporting_month_id: month };
    Object.assign(capital.points[index], identity, { snapshot_date: date });
    Object.assign(income.points[index], identity);
    Object.assign(state.months[[4, 3, 2, 0][index]], { month, id: month, snapshot_date: date });
  }
  Object.assign(state.months[1], { month: 12, snapshot_date: "2031-12-31" });
  for (const goal of state.goals)
    Object.assign(goal.achievement_forecast, { reporting_month_id: 11, as_of_date: dates[3] });
  const previous = capital.points[2];
  previous.liquid_capital_net = rub("2739600.00");
  previous.liquid_assets_total = rub("3129600.00");
  previous.allocation[0].amount = rub("729600.00");
  Object.assign(comparison, {
    current: capital.points[3],
    previous,
    liquid_capital_net_delta: rub("64300.00"),
    liquid_capital_net_delta_pct: "2.35",
    liquid_assets_total_delta: rub("74300.00"),
  });
  if (!comparison.explanation || !comparison.asset_class_deltas)
    throw Error("Missing comparison fixture");
  comparison.asset_class_deltas[0].amount = rub("74300.00");
  comparison.explanation.residual_asset_class_deltas[0].amount = rub("74300.00");
  comparison.growth_sources = {
    personal_savings: rub("50500.00"),
    passive_income_in_flow: rub("31200.00"),
    investment_and_passive_income_known_subtotal: rub("12600.00"),
  };
  comparison.capital_change = {
    reporting_month_id: 11,
    previous_reporting_month_id: 10,
    period_start: "2031-11-01",
    period_end: dates[3],
    component_basis: "known_subtotals",
    breakdown: null,
    reason_codes: [],
    flow_breakdown: {
      basis: "monthly_flow_v1",
      start: rub("2739600.00"),
      end: rub("2803900.00"),
      monthly_flow: rub("81700.00"),
      unexplained: rub("1200.00"),
      physical_gold_revaluation: zero,
      investment_valuation_difference: zero,
      investment_market_change: {
        ...zero,
        amount: rub("-18600.00"),
        known_subtotal: rub("-18600.00"),
      },
    },
  };
  income.latest_closed_report_id = 11;
  Object.assign(income.windows.rolling_12, {
    from: "2030-12",
    to: "2031-11",
    months_used: dates.map((d) => d.slice(0, 7)),
  });
  Object.assign(income.points[1], {
    passive_actual: rub("12000.00"),
    total_actual: rub("112000.00"),
  });
  Object.assign(income.points[2], {
    passive_actual: rub("16800.00"),
    total_actual: rub("116800.00"),
  });
  Object.assign(income.points[3], {
    passive_actual: rub("31200.00"),
    total_actual: rub("131200.00"),
  });
  state.spending = homeSpendingFixture(true);
  const amounts = {
    earned: rub("100000.00"),
    cashback: rub("0.00"),
    other_income: rub("500.00"),
    expenses: rub("50000.00"),
    personal_savings: rub("50500.00"),
    passive_income: rub("31200.00"),
    market: rub("-18600.00"),
    gold: rub("0.00"),
    assets_known: rub("12600.00"),
    valuation_difference: rub("0.00"),
    unexplained: rub("1200.00"),
    debt_effect: rub("-10000.00"),
  };
  const period = {
    months: 1,
    start_date: dates[2],
    end_date: dates[3],
    start: rub("2739600.00"),
    end: rub("2803900.00"),
    change: rub("64300.00"),
    report: { amounts, limitations: ["unexplained"], first_ahead: null },
    diary: null,
    seen_only_at_start: null,
    seen_only_at_end: null,
  };
  await page.route("**/api/analytics/capital-growth-history?reporting_month_id=11", (route) =>
    route.fulfill({
      json: {
        reporting_month_id: 11,
        points: [period],
        windows: [],
        boundary: "first_snapshot",
        comparable_months: 1,
      },
    }),
  );
  await page.goto("/v2");
  const result = page.getByRole("region", { name: "Результат инвестиций" });
  await expect(page.getByTestId("v2-capital-change")).toContainText("+64 300 ₽");
  await expect(page.getByText(/Не объяснено/)).toContainText("+1 200 ₽");
  await expect(page.getByRole("button", { name: /Доходы Зарплата/ })).toContainText("131 200 ₽");
  await expect(result.getByTestId("v2-home-returns-total")).toContainText("+12 600 ₽");
  await expect(result).toContainText("+31 200 ₽");
  await expect(result).toContainText("−18 600 ₽");
  for (const width of [1440, 1280, 1024]) {
    await page.setViewportSize({ width, height: 900 });
    await assertBounded(page);
    await page.screenshot({
      path: testInfo.outputPath(`november-${width}.png`),
      animations: "disabled",
    });
  }
  await page.getByRole("button", { name: /Разбор изменения капитала/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(/Прочие поступления\s*500/);
  await expect(dialog).toContainText(/Изменение капитала\s*\+64\s300/);
  await dialog.locator("summary").filter({ hasText: "Почему суммы по активам" }).press("Enter");
  await expect(dialog).toContainText("Охват может различаться");
  await expect(dialog).toHaveCSS("transform", "none");
  await page.screenshot({
    path: testInfo.outputPath("november-breakdown.png"),
    animations: "disabled",
  });
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  for (const label of [/Итого/, /Выплаты/, /Изменение цены/, /Ещё 1 строка/]) {
    await result.getByRole("button", { name: label }).click();
    await expect(dialog).toContainText("31.10.2031");
    await expect(dialog).toContainText("30.11.2031");
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
  }
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Home restores investment choice, focus and scroll after Back @viewport-owned", async ({
  page,
}, testInfo) => {
  const evidence = await installApi(page);
  evidence.state.resultsError = true;
  await page.setViewportSize({ width: 1024, height: 690 });
  await page.goto("/v2?step=review");
  const block = page.getByRole("region", { name: "Результат инвестиций" });
  await expect(block).toContainText("Результат временно недоступен");
  await expect(page.getByTestId("v2-capital")).toBeVisible();
  evidence.state.resultsError = false;
  await block.getByRole("button", { name: "Повторить" }).click();
  await expect(block).toContainText("+12 600 ₽");
  await page.getByRole("button", { name: "3 месяца" }).click();
  await block.getByRole("button", { name: "12 мес." }).click();
  const ticks = page
    .getByTestId("v2-capital-history")
    .locator(".recharts-cartesian-axis-tick-value")
    .filter({ hasText: /млн/ });
  await expect(ticks.first()).toBeVisible();
  const labels = await ticks.allTextContents();
  expect(labels.length).toBeGreaterThan(1);
  expect(new Set(labels).size).toBe(labels.length);
  await expect(block).toContainText("+425 000 ₽");
  await page.evaluate(() => window.scrollTo({ top: 240, behavior: "instant" }));
  const opener = block.getByRole("button", { name: /Север/ });
  await opener.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Счёт 1");
  await expect(dialog).toContainText("Счёт 2");
  await page.screenshot({ path: testInfo.outputPath("instrument.png"), animations: "disabled" });
  const go = dialog.getByRole("link", { name: /Инструмент в портфеле/ });
  await expect(go).toHaveAttribute(
    "href",
    "/v2/returns?view=results&month=91&months=12&instrument=isin%3ARU000SYN0001",
  );
  const y = () => page.evaluate(() => window.scrollY);
  expect(await y()).toBe(240);
  await go.click();
  await page.waitForURL((url) => url.pathname.startsWith("/v2/returns"));
  await page.goBack();
  await expect(dialog).toContainText("Счёт 2");
  await expect.poll(y).toBe(240);
  await page.keyboard.press("Escape");
  await expect(opener).toBeFocused();
  await expect.poll(y).toBe(240);
  await expect(block).toContainText("+425 000 ₽");
  await expect(page).toHaveURL(/step=review&homeRange=3&homeResult=12$/);
  await page.reload();
  await expect(block).toContainText("+425 000 ₽");
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Home sign counts open the same Portfolio rows and restore the annual result @viewport-owned", async ({
  page,
}, info) => {
  test.setTimeout(60000);
  const evidence = await installApi(page);
  const data = investmentResultsFixture({ reportingMonthId: 91 });
  data.snapshot_date = uiV2Months[0].snapshot_date;
  const year = data.windows[1];
  mixedWithArchive(year, true);
  let detailReads = 0;
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    expect(route.request().method()).toBe("GET");
    if (url.pathname === "/api/returns/investment-results") {
      expect(url.searchParams.get("reporting_month_id")).toBe("91");
      if (url.searchParams.get("view") === "summary") {
        const windows = data.windows.map(
          ({ positions, classes, accounts, instruments, ...summary }) => summary,
        );
        return route.fulfill({ json: { ...data, windows } });
      }
      detailReads++;
      return route.fulfill({ json: data });
    }
    if (url.pathname === "/api/returns/investment-results/monthly") {
      const monthly = url.searchParams.getAll("reporting_month_id").map((id) => ({
        ...investmentResultsFixture({
          reportingMonthId: Number(id),
          months: [1],
          view: "summary",
        }),
        snapshot_date: uiV2Months.find((m) => m.id === Number(id))?.snapshot_date,
      }));
      if (url.searchParams.has("detail_month_id")) {
        expect(url.searchParams.get("detail_month_id")).toBe("91");
        detailReads++;
        return route.fulfill({ json: { monthly, detail: data } });
      }
      return route.fulfill({
        json: url.searchParams.has("include_holdings")
          ? { monthly, holdings: { contract_version: "investment_holdings_v1", instruments: [] } }
          : monthly,
      });
    }
    if (url.pathname === "/api/returns/asset-result")
      return route.fulfill({ json: { performance: null } });
    if (url.pathname === "/api/deposits") return route.fulfill({ json: [] });
    if (url.pathname === "/api/returns/instrument-card")
      return route.fulfill({
        json: instrumentCardFixture(url.searchParams.get("isin") ?? undefined),
      });
    if (url.pathname.startsWith("/api/instruments/reference/by-isin/"))
      return route.fulfill({
        json: instrumentReferenceFixture(url.pathname.split("/").at(-1) ?? ""),
      });
    return route.fallback();
  });
  await page.goto("/v2?homeRange=3");
  const home = page.getByRole("region", { name: "Результат инвестиций" });
  await home.scrollIntoViewIfNeeded();
  await expect(home.getByRole("listitem")).toHaveCount(4);
  await home.getByRole("button", { name: "12 мес." }).press("Enter");
  const classes = home.locator("summary").filter({ hasText: "Вклад по классам" });
  const status = home.locator("summary").filter({ hasText: "известная часть" });
  await expect(home.getByTestId("v2-home-returns-total")).toContainText("≈ −144 501 ₽*");
  await expect(home.getByRole("list")).toHaveCount(0);
  await expect(status).toHaveCount(1);
  await status.press("Enter");
  await expect(home.getByText(/Нет закрытых отчётов за 1 мес/)).toBeVisible();
  await status.press("Enter");
  await classes.press("Enter");
  await expect(home).toContainText("+500,01 ₽");
  await expect(home).toContainText("≈ −400 000,98 ₽*");
  for (const width of [1280, 1440]) {
    await page.setViewportSize({ width, height: 820 });
    await page.emulateMedia({ reducedMotion: width === 1280 ? "reduce" : "no-preference" });
    for (const theme of ["light", "dark"]) {
      const toggle = page.getByRole("button", {
        name: theme === "dark" ? "Тёмная тема" : "Светлая тема",
      });
      if (await toggle.isVisible()) await toggle.click();
      await home.getByRole("link", { name: "В минусе 2" }).hover();
      await assertBounded(page);
      await home.screenshot({
        path: info.outputPath(`class-results-${width}-${theme}.png`),
        animations: "disabled",
      });
    }
  }
  expect(detailReads).toBe(0);
  await classes.press("Enter");
  for (const [label, accounts] of [
    [/Выплаты/, ["Счёт 1", "Счёт 2"]],
    [/Изменение цены/, ["Счёт 2", "Счёт 1"]],
  ] as const) {
    await home.getByRole("button", { name: label }).press("Enter");
    const dialog = page.getByRole("dialog");
    const rows = dialog.locator("summary");
    await expect(rows.first()).toContainText("Север");
    await expect(rows.last()).toContainText(/Маяк.*Нет данных/);
    await rows.first().press("Enter");
    await expect(dialog.locator("details[open] b")).toHaveText([...accounts]);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
  }
  const table = page.getByRole("table", { name: "Результат по инструментам" });
  const url = page.url();
  for (const [filter, label, count] of [
    ["negative", "В минусе 2", 2],
    ["unknown", "Без оценки 1", 1],
    ["archived", "Архивные 1", 1],
    ["zero", "Ноль 1", 1],
    ["known", "Известные 5", 5],
    ["positive", "В плюсе 2", 2],
  ] as const) {
    const link = home.getByRole("link", {
      name: filter === "known" ? /Показать известные суммы/ : label,
    });
    await link.focus();
    const scroll = await page.evaluate(() => window.scrollY);
    await link.press("Enter");
    await expect(page).toHaveURL(
      `/v2/returns?view=results&month=91&months=12&filter=${filter}&order=impact#result-table`,
    );
    await expect(page.getByRole("button", { name: label })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("searchbox")).toBeInViewport();
    await expect(table.locator("tbody tr")).toHaveCount(count);
    if (filter === "negative") await expect(table).toContainText(/Золото.*Запад.*Позиция закрыта/);
    if (filter === "unknown") await expect(table).toContainText(/Восток.*Без оценки/);
    if (filter === "archived") {
      await expect(table).toContainText(/Маяк.*Вне периода/);
      await table.getByRole("button", { name: /Маяк/ }).press("Enter");
      const card = page.getByRole("dialog").getByRole("link", { name: /Карточка бумаги/ });
      await card.press("Enter");
      await expect(page).toHaveURL(/instrument\/RU000SYN0008/);
      await page.goBack();
      await expect(card).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(page.getByRole("button", { name: label })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    }
    if (filter === "zero") await expect(table).toContainText(/Вклад.*31.07.2031.*0\s₽/);
    if (filter === "positive") {
      await expect(table).toContainText(/Север.*2 счёта.*Вклад.*30.06.2031/);
      const north = table.getByRole("button", { name: /Север/ });
      await north.press("Enter");
      const card = page.getByRole("dialog").getByRole("link", { name: /Карточка бумаги/ });
      await card.press("Enter");
      await expect(page.getByRole("button", { name: "Найти точную привязку" })).toBeVisible();
      await expect(page.getByText(/В таблице выбран период 31.07.2030 — 31.07.2031/)).toBeVisible();
      await page.goBack();
      await expect(card).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(north).toBeFocused();
      await expect(table.locator("tbody tr")).toHaveCount(2);
    }
    await page.goBack();
    await expect(page).toHaveURL(url);
    await expect(link).toBeFocused();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeCloseTo(scroll, 0);
  }
  await page.reload();
  await expect(home.getByRole("link", { name: "Ноль 1" })).toBeVisible();
  await home.getByRole("button", { name: "Июль" }).press("Enter");
  await expect(home.getByRole("listitem")).toHaveCount(4);
  await expect(status).toHaveCount(0);
  const monthly = home.getByRole("link", { name: "В плюсе 3" });
  await monthly.press("Enter");
  await expect(page).toHaveURL(/month=91&months=1&filter=positive&order=impact#result-table$/);
  await expect(table.locator("tbody tr")).toHaveCount(3);
  await page.goBack();
  await expect(monthly).toBeFocused();
  await expect(home.getByRole("button", { name: "Июль" })).toHaveAttribute("aria-pressed", "true");
  expect(evidence.errors).toEqual([]);
  expect(evidence.unexpected).toEqual([]);
});

test("ui-v2 Home distinguishes exact zero, unknown results and no rows @viewport-owned", async ({
  page,
}) => {
  const evidence = await installApi(page);
  const data = investmentResultsFixture({ reportingMonthId: 91, view: "summary" });
  data.snapshot_date = uiV2Months[0].snapshot_date;
  const [month, year] = data.windows;
  for (const w of data.windows) {
    w.leaders = [];
    for (const a of Object.values(w.totals)) {
      a.known_kopecks = w === month ? "0" : null;
      a.coverage = w === month ? "complete" : "unavailable";
    }
    w.class_results = { stock: w.totals.result };
    w.sign_counts = {
      positive: 0,
      negative: 0,
      zero: w === month ? 2 : 0,
      unknown: w === year ? 2 : 0,
    };
    w.others = {
      count: w.sign_counts.zero,
      amount_kopecks: w.totals.result.known_kopecks,
      unranked_count: 0,
    };
  }
  await page.route("**/api/returns/investment-results?*", (route) => route.fulfill({ json: data }));
  await page.goto("/v2");
  const home = page.getByRole("region", { name: "Результат инвестиций" });
  await home.scrollIntoViewIfNeeded();
  await expect(home.getByText("Все известные результаты равны нулю.")).toBeVisible();
  await expect(home.getByTestId("v2-home-returns-total")).toContainText("0 ₽");
  await expect(home.getByRole("link", { name: "Ноль 2" })).toBeVisible();
  await home.getByRole("button", { name: "12 мес." }).press("Enter");
  await expect(home.getByRole("link", { name: "Без оценки 2" })).toBeVisible();
  await expect(home.getByTestId("v2-home-returns-total")).toContainText("—");
  await expect(home.getByRole("link", { name: /Показать известные/ })).toHaveCount(0);
  year.sign_counts.unknown = 0;
  year.class_results = {};
  await page.reload();
  await expect(home.getByText("Нет данных о позициях за этот период.")).toBeVisible();
  await expect(home.getByRole("link")).toHaveCount(0);
  expect(evidence.errors).toEqual([]);
  expect(evidence.unexpected).toEqual([]);
});

test("ui-v2 Home passive hover keeps tooltip without a full-height cursor", async ({
  page,
}, testInfo) => {
  const evidence = await installApi(page);
  await page.goto("/v2");
  await page.getByRole("button", { name: /Пассивный доход/ }).click();
  const chart = page.getByTestId("v2-passive-history");
  await expect(chart).toHaveAttribute("data-point-count", "3");
  await chart.getByRole("button").first().hover();
  await expect(chart.getByRole("tooltip")).toBeVisible();
  await expect(chart.locator(".recharts-tooltip-cursor")).toHaveCount(0);
  await capture(page, testInfo, "ui-v2-passive-hover");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Home partial capital coverage stays beside the known subtotal", async ({
  page,
}, testInfo) => {
  const evidence = await installApi(page, "coverage");
  await page.goto("/v2");
  await expect(page.getByTestId("v2-capital")).toHaveText("2 803 900 ₽");
  const notes = page.getByTestId("portfolio-coverage-note");
  await expect(notes).toHaveCount(1);
  await expect(notes.nth(0)).toContainText("Синтетический старый вклад");

  await notes.nth(0).getByRole("button", { name: "Подробнее" }).click();
  await expect(notes.nth(0)).toContainText(
    "Не хватает снимка за Июль 2031: Синтетический старый вклад",
  );
  await assertBounded(page);
  await capture(page, testInfo, "issue-538-home-partial");
  await page.getByRole("button", { name: /Разбор изменения капитала/ }).click();
  await expect(notes.nth(1)).toContainText("Синтетический старый вклад");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Home linked pair: gross details and fixed residuals", async ({ page }, testInfo) => {
  const evidence = await installApi(page);
  const comparison = evidence.state.comparison;
  if (!comparison.explanation || !comparison.current || !comparison.previous)
    throw new Error("Missing comparison fixture");
  comparison.explanation.pairs = [
    {
      account_id: 7,
      account_name: "Синтетический накопительный счёт с длинным названием",
      previous: {
        debt_id: 5,
        debt_name: "Синтетическая кредитка ранее",
        account_balance: { amount: "100.00", currency: "RUB" },
        debt_balance: { amount: "80.00", currency: "RUB" },
        net_contribution: { amount: "20.00", currency: "RUB" },
      },
      current: {
        debt_id: 6,
        debt_name: "Синтетическая кредитка сейчас",
        account_balance: { amount: "40.00", currency: "RUB" },
        debt_balance: { amount: "20.00", currency: "RUB" },
        net_contribution: { amount: "20.00", currency: "RUB" },
      },
      net_contribution_delta: { amount: "0.00", currency: "RUB" },
    },
  ];
  comparison.explanation.noncomparable_account_ids = [8];
  comparison.explanation.residual_asset_class_deltas[0].amount.amount = "52660.00";
  comparison.explanation.residual_debt_contribution_delta.amount = "-10060.00";
  await page.goto("/v2");
  await page.getByRole("button", { name: /Разбор изменения капитала/ }).click();
  const summary = page.locator("summary").filter({ hasText: "Синтетический накопительный" });
  await expect(summary).toHaveCount(1);
  await summary.click();
  await expect(page.getByText(/Синтетическая кредитка ранее/)).toBeVisible();
  const linkageHelp = page.getByRole("button", { name: "Почему часть счетов не объединена" });
  await linkageHelp.focus();
  await page.keyboard.press("Enter");
  await expect(linkageHelp).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("tooltip")).toContainText(
    "Для части счетов нет явной связи на обоих отчётах: изменение пары недоступно, суммы сохранены в остальных строках.",
  );
  const tip = page.getByRole("dialog").getByRole("tooltip");
  await expect
    .poll(() =>
      tip.evaluate((element) => {
        const rect = element.getBoundingClientRect();
        return element.contains(
          document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2),
        );
      }),
    )
    .toBe(true);
  await assertBounded(page);
  await capture(page, testInfo, "issue-651-linked-pair-expanded");
  await page.keyboard.press("Escape");
  await expect(tip).toHaveCount(0);
  await expect(linkageHelp).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: /Разбор изменения капитала/ })).toBeFocused();
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

for (const scene of ["no-closed", "first-closed", "zero", "passive-error"] as const) {
  test(`ui-v2 Home state ${scene}: honest partial result`, async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== "1440x900", "State evidence captured once");
    const evidence = await installApi(page, scene);
    await page.goto("/v2");
    if (scene === "no-closed") {
      await expect(page.getByRole("heading", { name: "Закрой первый отчёт" })).toBeVisible();
      await expect(page.getByTestId("v2-capital")).toHaveCount(0);
      await expect(page.getByTestId("v2-draft-action")).toBeVisible();
    } else {
      await expect(page.getByTestId("v2-capital")).toBeVisible();
      if (scene === "first-closed") {
        await expect(page.getByText("Пока нет базы сравнения")).toBeVisible();
        await expect(page.getByText("Нужны два закрытых отчёта для сравнения")).toBeVisible();
        await page.getByRole("button", { name: /Пассивный доход/ }).click();
        await expect(page.getByTestId("v2-passive-history")).toHaveAttribute(
          "data-point-count",
          "1",
        );
        await expect(page.getByText("35,0%", { exact: true })).toBeVisible();
      }
      if (scene === "zero") {
        await expect(page.getByTestId("v2-capital")).toHaveText("0 ₽");
        await expect(page.getByTestId("v2-capital-change")).toHaveText("−2 761 300 ₽");
        await expect(page.getByTestId("v2-passive-actual")).toHaveText("0 ₽");
        await page.getByRole("button", { name: /Пассивный доход/ }).click();
        await expect(page.getByTestId("v2-passive-history")).toHaveAttribute(
          "data-point-count",
          "4",
        );
        await expect(page.getByText("21,9%", { exact: true })).toBeVisible();
        await expect(page.getByRole("link", { name: /Пассивный доход/ })).toHaveAttribute(
          "href",
          "/v2/income/goals?month=91&goal=2",
        );
      }
      if (scene === "passive-error") {
        await expect(page.getByTestId("v2-passive-actual")).toHaveCount(0);
        await expect(page.getByTestId("v2-capital-history")).toBeVisible();
        await expect(page.getByText("Доходы временно недоступны").first()).toBeVisible();
      }
    }
    await assertBounded(page);
    await capture(page, testInfo, `ui-v2-home-${scene}`);
    expect(evidence.unexpected).toEqual([]);
    expect(evidence.errors).toEqual([]);
  });
}

test("ui-v2 Home interactions: history windows and native navigation preserve semantics", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Interaction proof once");
  const evidence = await installApi(page);
  await page.goto("/v2?month=12&step=actual_payouts");
  await expect(page.getByTestId("v2-capital")).toBeVisible();
  const period = page.getByRole("group", { name: "Период графика" });
  await period.getByRole("button", { name: "3 месяца" }).click();
  await expect(period.getByRole("button", { name: "3 месяца" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(period.getByRole("button", { name: "12 месяцев" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  await expect(page.getByTestId("v2-capital-history")).toHaveAttribute("data-point-count", "2");
  await expect(
    page.getByRole("link", { name: "Открыть этот раздел в предыдущем интерфейсе →" }),
  ).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Обзор" })).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "К содержанию" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#v2-main")).toBeFocused();
  await expect(page.locator("#v2-main")).toHaveCSS("outline-style", "solid");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 back to top desktop: appears after meaningful scroll and restores main focus", async ({
  page,
}, testInfo) => {
  test.skip(
    !["chromium", "1440x900"].includes(testInfo.project.name),
    "Back-to-top browser evidence runs once per desktop harness",
  );
  const evidence = await installApi(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/v2");
  await expect(page.getByRole("heading", { name: "Обзор" })).toBeVisible();

  await page.setViewportSize({ width: 1440, height: 560 });
  const backToTop = page.getByRole("button", { name: "Наверх" });
  await expect(page.getByTestId("v2-capital")).toHaveText("2 803 900 ₽");
  await expect(backToTop).toHaveCount(0);
  await page.evaluate(() => window.scrollTo({ top: 360, behavior: "auto" }));
  await expect(backToTop).toBeVisible();
  await expect(backToTop).toHaveAttribute("aria-controls", "v2-main");
  const box = await backToTop.boundingBox();
  expect(box).not.toBeNull();
  if (!box) throw new Error("Back-to-top button has no visible bounding box");
  expect(box.x).toBeGreaterThanOrEqual(0);
  const main = await page.locator("#v2-main").boundingBox();
  if (!main) throw new Error("Missing main content");
  expect(box.x + box.width).toBeLessThanOrEqual(main.x);
  expect(box.y + box.height).toBeLessThanOrEqual(561);
  await assertBounded(page);

  await capture(page, testInfo, "ui-v2-back-to-top-desktop");
  await backToTop.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#v2-main")).toBeFocused();
  await expect
    .poll(() => page.evaluate(() => Math.max(window.scrollY, document.documentElement.scrollTop)))
    .toBeLessThan(320);

  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Home desktop long values: hierarchy and actions remain operable", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Unique desktop evidence captured once");
  const evidence = await installApi(page);
  if (!evidence.state.comparison.current)
    throw new Error("Synthetic comparison has no current report");
  evidence.state.comparison.current.liquid_capital_net.amount = "9876543210123.45";
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/v2");
  await expect(page.getByTestId("v2-capital")).toContainText("9 876 543 210 123 ₽");
  await expect(page.getByTestId("v2-draft-action")).toBeVisible();
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-home-desktop-long-values");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Home draft workflow error never exposes a stale recommendation", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Failure-state proof once");
  const evidence = await installApi(page);
  evidence.state.workflowError = true;
  await page.goto("/v2");
  await expect(page.getByRole("link", { name: /Рабочий месяц: Август/ })).toHaveAttribute(
    "href",
    "/v2/close?month=12",
  );
  await expect(page.getByRole("button", { name: "Проверить следующий шаг" })).toBeVisible();
  await expect(page.getByTestId("v2-draft-action")).toHaveCount(0);
  await expect(page.getByTestId("v2-capital")).toBeVisible();
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-home-draft-action-error");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

function closeReadyWorkflow(): MonthCloseWorkflow {
  const workflow = structuredClone(makeUiV2Workflow());
  const finalStep = workflow.steps.find((step) => step.id === "final_review_close");
  if (!finalStep) throw new Error("Synthetic final close step is missing");
  finalStep.primary_action = {
    id: "confirm_close",
    label: "Месяц",
    target: "confirm_close",
  };
  finalStep.state = "ready";
  return workflow;
}

function closePersistedWorkflow(workflow: MonthCloseWorkflow): MonthCloseWorkflow {
  const closed = structuredClone(workflow);
  closed.month.status = "closed";
  closed.recommended_step_id = "next_month_outlook";
  if (closed.final_review.available) closed.final_review.month_header.status = "closed";
  for (const step of closed.steps) step.primary_action = null;
  closed.outlook = {
    available: false,
    reason_code: "no_known_dated_events",
    source_month: { ...closed.month },
    next_month: null,
    upcoming_14_days: null,
    upcoming_30_days: null,
    known_event_count: 0,
    evidence_version: "ui-v2-browser-closed-v1",
  };
  return closed;
}

async function installCloseApi(page: Page) {
  const state = {
    workflow: closeReadyWorkflow(),
    months: structuredClone(uiV2Months),
  };
  const errors: string[] = [];
  const unexpected: string[] = [];
  const requests: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (!["127.0.0.1", "localhost"].includes(url.hostname)) unexpected.push(url.origin);
  });
  await page.route("**/api/**", async (route) => {
    if (await fulfillCurrentMonth(route, state.workflow.month)) return;
    if (await fulfillSalaryRead(route)) return;
    const request = route.request();
    const url = new URL(request.url());
    if (!url.pathname.startsWith("/api/")) {
      await route.continue();
      return;
    }
    const method = request.method();
    requests.push(`${method} ${url.pathname}${url.search}`);
    let json: unknown;
    if (method === "POST" && url.pathname === "/api/months/12/close") {
      state.workflow = closePersistedWorkflow(state.workflow);
      state.months = state.months.map((month) =>
        month.id === 12 ? { ...month, status: "closed" as const } : month,
      );
      json = state.workflow.month;
    } else if (method !== "GET") {
      unexpected.push(`${method} ${url.pathname}`);
      await route.abort();
      return;
    } else if (url.pathname === "/api/months") {
      json = state.months;
    } else if (url.pathname === "/api/months/12/close-workflow") {
      json = state.workflow;
    } else if (url.pathname === "/api/months/12") {
      json = state.workflow.month;
    } else if (url.pathname === "/api/spending/close/12") {
      json = {
        reporting_month_id: 12,
        month: "2031-08",
        lifecycle: state.workflow.month.status,
        report_kopecks: 0,
        basis: "manual",
        status: "missing",
        exception_count: 0,
      };
    } else if (url.pathname === "/api/returns/investment-results") {
      json = syntheticApiResponse(url, "GET")?.json;
    } else if (/^\/api\/spending\/months\/2031-0[78]$/.test(url.pathname)) {
      json = { month: url.pathname.split("/").at(-1), loaded: false, total: null };
    } else if (url.pathname === "/api/months/12/close-readiness") {
      json = { ...state.workflow.month, can_close: state.workflow.readiness.can_close, items: [] };
    } else if (url.pathname === "/api/positions" && url.search === "?month_id=12") {
      json = [];
    } else if (url.pathname === "/api/broker-months" && url.search === "?reporting_month_id=12") {
      json = [];
    } else if (
      url.pathname === "/api/broker-months/intakes" &&
      ["?reporting_month_id=12&include_unbound=true", "?include_unbound=true"].includes(url.search)
    ) {
      json = [];
    } else if (url.pathname === "/api/accounts" || url.pathname === "/api/instruments") {
      json = [];
    } else if (url.pathname === "/api/health") {
      json = { status: "ok", version: "0.9.0-synthetic" };
    } else if (url.pathname === "/api/analytics/closed-report-comparison") {
      json = makeUiV2Comparison();
    } else if (url.pathname === "/api/returns/home-summary") {
      json = homeSummaryFixture();
    } else if (url.pathname === "/api/analytics/capital-composition") {
      json = makeUiV2CapitalHistory();
    } else if (url.pathname === "/api/analytics/total-income") {
      json = totalIncomeFixture(Number(url.searchParams.get("month_id") ?? 91));
    } else if (url.pathname === "/api/analytics/passive-income") {
      json = makeUiV2PassiveHistory();
    } else if (url.pathname === "/api/goals/summary") {
      json = makeUiV2Goals();
    } else {
      unexpected.push(`${method} ${url.pathname}`);
      await route.fulfill({
        status: 404,
        json: { error: { code: "synthetic_missing", message: "Missing fixture", details: [] } },
      });
      return;
    }
    await route.fulfill({ status: 200, json });
  });
  return { errors, requests, state, unexpected };
}

test("ui-v2 Monthly Close desktop: final review, Close and Home journey", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Interaction proof once");
  const evidence = await installCloseApi(page);
  await page.goto("/v2");
  const resume = page.getByRole("link", {
    name: /Рабочий месяц: Август.2031, 4 из 9 шагов. Продолжить/,
  });
  await expect(resume).toHaveAttribute("href", "/v2/close?month=12&step=market_quotes");
  await resume.click();
  await expect(page).toHaveURL(/\/v2\/close\?month=12&step=market_quotes$/);
  await expect(page.locator('dl[aria-label="Итоги месяца"]')).toBeVisible();
  await page.getByRole("button", { name: "Закрыть месяц" }).click();
  await expect(page.getByRole("alertdialog", { name: "Закрыть месяц?" })).toBeVisible();
  await page.getByRole("button", { name: "Закрыть", exact: true }).click();
  await expect(page.getByText("Месяц закрыт", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/из 8 шагов/)).toHaveCount(0);
  await capture(page, testInfo, "ui-v2-close-closed-desktop");

  await page.getByRole("link", { name: "Открыть «Обзор»" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Обзор" })).toBeVisible();
  await expect(
    page.getByRole("link", { name: /Рабочий месяц: Август.2031, Закрыт/ }),
  ).toHaveAttribute("href", "/v2/close?month=12");
  await expect(page.getByTestId("v2-draft-action")).toHaveCount(0);
  expect(
    evidence.requests.filter((request) => request === "POST /api/months/12/close"),
  ).toHaveLength(1);
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Month desktop: legacy payout return has one Close panel without the wizard", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Unique desktop evidence captured once");
  const evidence = await installCloseApi(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/v2/close?month=12&step=actual_payouts");
  await expect(page.locator('dl[aria-label="Итоги месяца"]')).toBeVisible();
  await expect(page.getByRole("button", { name: "Закрыть месяц", exact: true })).toHaveCount(1);
  await expect(page.getByRole("list", { name: "Шаги закрытия" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Выбрать выписку с выплатами" })).toHaveCount(0);
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-close-desktop-payout-step");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

type CapitalScene =
  | "normal"
  | "no-closed"
  | "first-closed"
  | "zero"
  | "partial"
  | "coverage"
  | "readiness-missing"
  | "readiness-empty"
  | "excluded";

/** Coherent readiness projection mirroring the synthetic performance fixture. */
function makeReadinessBody(performance: ReturnType<typeof makeUiV2Performance>) {
  const available = performance.xirr.availability === "available";
  return {
    schema_version: 1,
    scope: "portfolio",
    account_id: null,
    start_date: "2031-05-31",
    end_date: "2031-07-31",
    performance_currency: "RUB",
    xirr: { ...performance.xirr, account_id: null },
    twrr: performance.twrr,
    evidence: {
      scope: "portfolio",
      account_id: null,
      start_date: "2031-05-31",
      end_date: "2031-07-31",
      performance_currency: "RUB",
      availability: available ? "available" : "not_computable",
      reason_codes: [],
      scope_membership: {
        status: "complete",
        account_ids: [3],
        missing_or_ambiguous_account_ids: [],
        reason_codes: [],
      },
      cash_boundary_coverage: {
        status: "complete",
        account_ids: [3],
        missing_or_incomplete_account_ids: [],
        reason_codes: [],
      },
      in_kind_boundary_coverage: {
        status: "complete",
        account_ids: [],
        missing_or_incomplete_account_ids: [],
        reason_codes: [],
      },
    },
    diagnostics: [],
  };
}

function makeExcludedReadiness(performance: ReturnType<typeof makeUiV2Performance>, url: URL) {
  const body = makeReadinessBody(performance);
  const scope = url.searchParams.get("scope") === "account" ? "account" : "portfolio";
  const accountId = scope === "account" ? Number(url.searchParams.get("account_id")) : null;
  const reasons = [
    "not_computable_opening_valuation_missing",
    "not_computable_closing_valuation_missing",
    "not_computable_scope_membership_history_missing",
    "mybroker_excluded_source_impact",
  ];
  for (const metric of [body.xirr, body.twrr]) {
    Object.assign(metric, {
      scope,
      account_id: accountId,
      value: null,
      availability: "not_computable",
      quality: "unavailable",
      reason_codes: reasons,
    });
  }
  const refs = {
    account_ids: [],
    reporting_month_ids: [],
    external_flow_ids: [],
    legacy_flow_ids: [],
    movement_ids: [],
    boundary_group_ids: [],
    dates: [],
  };
  return {
    ...body,
    scope,
    account_id: accountId,
    evidence: {
      ...body.evidence,
      scope,
      account_id: accountId,
      availability: "not_computable",
      reason_codes: reasons,
      scope_membership: {
        status: "unknown",
        account_ids: [3],
        missing_or_ambiguous_account_ids: [3],
        reason_codes: [reasons[2]],
      },
      cash_boundary_coverage: {
        status: "unknown",
        account_ids: [],
        missing_or_incomplete_account_ids: [],
        reason_codes: [],
      },
      in_kind_boundary_coverage: {
        status: "unknown",
        account_ids: [],
        missing_or_incomplete_account_ids: [],
        reason_codes: [],
      },
    },
    diagnostics: [
      "opening_valuation",
      "closing_valuation",
      "membership_history",
      "excluded_source",
    ].map((key, index) => ({
      key,
      reason_codes: [reasons[index]],
      affected_metrics: ["xirr", "twrr"],
      category: "limitation",
      refs,
      action: {
        kind: "inspect_result",
        capability: "source_required",
        params: refs,
        verify: "reread_readiness",
      },
    })),
  };
}

async function installCapitalApi(page: Page, scene: CapitalScene = "normal") {
  const candidateScene = scene === "readiness-missing" || scene === "readiness-empty";
  const readinessFor = (url: URL) => {
    const body = makeExcludedReadiness(state.performance, url);
    if (!candidateScene) return body;
    const ids = scene === "readiness-empty" ? [] : [1, 3];
    const accountId = body.account_id;
    body.evidence.scope_membership.account_ids = accountId === null ? ids : [accountId];
    body.evidence.scope_membership.missing_or_ambiguous_account_ids =
      accountId === null ? ids : [accountId];
    body.diagnostics = body.diagnostics.filter(
      (diagnostic) => diagnostic.key !== "excluded_source",
    );
    if (accountId === 1) {
      Object.assign(body.xirr, {
        value: "0.00",
        availability: "available",
        quality: "exact",
        reason_codes: [],
      });
    }
    return body;
  };
  const firstClosed = scene === "first-closed";
  const zero = scene === "zero";
  const partial = scene === "partial";
  const state = {
    months:
      scene === "no-closed"
        ? [uiV2Months[1]]
        : scene === "first-closed"
          ? [uiV2Months[0], uiV2Months[1]]
          : uiV2Months,
    brokerMonths: [] as BrokerMonthReadback[],
    accounts: scene === "readiness-empty" ? [] : uiV2Accounts,
    monthsError: false,
    propertiesError: partial,
    riskError: partial,
    instrumentsError: partial,
    comparison: makeUiV2Comparison({ firstClosed, zero }),
    composition: makeUiV2CapitalHistory({ firstClosed, zero }),
    risk: makeUiV2RiskAllocation(),
    dashboard: makeUiV2Dashboard(),
    cash: makeUiV2Cash(),
    deposits: makeUiV2Deposits(),
    positions: makeUiV2Positions(),
    debts: makeUiV2Debts(),
    properties: makeUiV2Properties(),
    performance: makeUiV2Performance(),
  };
  if (zero) {
    // Risk uses raw class keys; zero only the values, not its dimension keys.
    for (const metric of [state.risk.allocation_by_asset_class, state.risk.allocation_by_account]) {
      metric.denominator.amount = "0.00";
      metric.covered_amount.amount = "0.00";
      metric.unallocated_amount.amount = "0.00";
      metric.coverage_pct = null;
      for (const item of metric.items) {
        item.amount.amount = "0.00";
        item.share_pct = null;
      }
    }
    state.risk.top_positions.denominator.amount = "0.00";
    state.risk.top_positions.top_amount.amount = "0.00";
    state.risk.top_positions.top_share_pct = null;
    state.risk.top_positions.items = [];
  }
  if (scene === "coverage" && state.comparison.current) {
    state.comparison.current.portfolio_source_coverage = {
      status: "partial",
      reason_codes: ["active_account_snapshot_missing"],
      missing_account_ids: [2],
    };
    const latest = state.composition.points.at(-1);
    if (!latest) throw new Error("Missing current composition fixture");
    latest.portfolio_source_coverage = state.comparison.current.portfolio_source_coverage;
  }
  const unexpected: string[] = [];
  const reads: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  if (scene === "excluded" || scene === "readiness-missing") {
    page.on("console", (message) => {
      if (
        message.type() === "error" &&
        message.text().includes("Encountered two children with the same key")
      )
        errors.push(message.text());
    });
  }
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (!["127.0.0.1", "localhost"].includes(url.hostname))
      unexpected.push(`external: ${url.origin}`);
  });
  await page.route("**/api/**", async (route) => {
    if (await fulfillCurrentMonth(route)) return;
    if (await fulfillSalaryRead(route)) return;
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
    const returnsHost =
      url.pathname === "/api/returns/home-summary"
        ? homeSummaryFixture()
        : url.pathname === "/api/returns/overall"
          ? overallFixture()
          : returnsDiagnosticsFixture(url, state.accounts);
    if (url.pathname === "/api/returns/investment-results") {
      const id = Number(url.searchParams.get("reporting_month_id"));
      const month = state.months.find((m) => m.id === id);
      const data = investmentResultsFixture({ reportingMonthId: month?.month ?? 7 });
      json = { ...data, reporting_month_id: id, snapshot_date: month?.snapshot_date };
    } else if (url.pathname.startsWith("/api/owner-reference/savings/")) {
      json = {
        as_of: state.months.find((m) => String(m.id) === url.pathname.split("/").at(-1))
          ?.snapshot_date,
        records: [],
      };
    } else if (url.pathname === "/api/analytics/capital-growth-history") {
      json = {
        reporting_month_id: Number(url.searchParams.get("reporting_month_id")),
        points: [],
        windows: [],
      };
    } else if (returnsHost) {
      json = returnsHost;
    } else if (url.pathname === "/api/months") {
      json = state.months;
      status = state.monthsError ? 503 : 200;
    } else if (url.pathname === "/api/broker-months") {
      expect(url.searchParams.get("reporting_month_id")).toBe("12");
      json = state.brokerMonths;
    } else if (url.pathname === "/api/analytics/closed-report-comparison") {
      json = state.comparison;
    } else if (url.pathname === "/api/analytics/capital-composition") {
      json = state.composition;
    } else if (url.pathname === "/api/analytics/risk-allocation") {
      json = state.risk;
      status = state.riskError ? 503 : 200;
    } else if (
      [uiV2CapitalMonthId, uiV2CapitalPreviousMonthId].some(
        (id) => url.pathname === `/api/months/${id}/dashboard`,
      )
    ) {
      json = state.dashboard;
    } else if (url.pathname === "/api/cash-balances") {
      json = state.cash;
    } else if (url.pathname === "/api/deposits") {
      json = state.deposits;
    } else if (url.pathname === "/api/positions") {
      json = state.positions;
    } else if (url.pathname === "/api/debts") {
      json = state.debts;
    } else if (url.pathname === "/api/properties") {
      json = state.properties;
      status = state.propertiesError ? 503 : 200;
    } else if (url.pathname === "/api/accounts") {
      json = state.accounts;
    } else if (url.pathname === "/api/instruments") {
      json = uiV2Instruments;
      status = state.instrumentsError ? 503 : 200;
    } else if (url.pathname === "/api/performance/attribution") {
      json = state.performance.attribution;
    } else if (url.pathname === "/api/performance/readiness") {
      json = makeReadinessBody(state.performance);
      if (scene === "excluded" || candidateScene) json = readinessFor(url);
    } else if (
      (scene === "excluded" || candidateScene) &&
      [
        "/api/performance/valuation-captures",
        "/api/performance/membership",
        "/api/performance/preparation",
      ].includes(url.pathname)
    ) {
      const readiness = readinessFor(url);
      const context = {
        scope: readiness.scope,
        account_id: readiness.account_id,
        start_date: readiness.start_date,
        end_date: readiness.end_date,
      };
      if (url.pathname.endsWith("valuation-captures")) {
        json = {
          ...context,
          schema_version: 1,
          performance_currency: "RUB",
          targets: [],
          captured: null,
          readiness,
        };
      } else if (url.pathname.endsWith("membership")) {
        json = {
          ...context,
          rows: [],
          identity: "synthetic-history",
          form_token: "synthetic-form",
          readiness,
        };
      } else {
        json = {
          ...context,
          evidence_token: "synthetic",
          flows: [],
          transfer_links: [],
          cash_coverages: [],
          in_kind_coverages: [],
          movements: [],
          cash_balances: [],
          months: [],
        };
      }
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
  return { errors, reads, state, unexpected };
}

for (const scene of ["closed-only", "draft-only", "both", "inaccessible"] as const) {
  test(`ui-v2 Capital DRAFT ${scene}: native facts and isolation @viewport-owned`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width: scene === "both" ? 1440 : 1280, height: 900 });
    const evidence = await installCapitalApi(page);
    if (scene === "closed-only")
      evidence.state.months = uiV2Months.filter((m) => m.status === "closed");
    if (scene === "draft-only") evidence.state.months = [uiV2Months[1]];
    if (scene !== "closed-only")
      evidence.state.brokerMonths = [makeCapitalDraft(scene === "inaccessible" ? 999 : 3)];
    await page.goto("/v2/capital");
    const preview = page.getByRole("region", {
      name: "Черновик / предварительная оценка, не закрытый месяц",
    });
    if (scene === "draft-only") {
      await expect(page.getByRole("heading", { name: "Закрой первый отчёт" })).toBeVisible();
      await expect(page.getByTestId("capital-net")).toHaveCount(0);
      expect(evidence.reads.some((r) => r.includes("/api/analytics/"))).toBe(false);
    } else {
      await expect(page.getByTestId("capital-net")).toHaveText("2 803 900 ₽");
      await page.getByRole("button", { name: /Ликвидный капитал/ }).click();
      await expect(page.getByTestId("capital-assets")).toHaveText("3 203 900 ₽");
      await page.keyboard.press("Escape");
      await expect(page.locator("dialog").filter({ hasText: "Крупнейшие позиции" })).toBeHidden();
    }
    if (scene === "closed-only" || scene === "inaccessible") {
      await expect(preview).toHaveCount(0);
    } else {
      await expect(preview).toBeVisible();
      await expect(preview.getByRole("table", { name: /Позиции DRAFT/ })).toContainText(
        "1 234,56 ₽",
      );
      await expect(preview.getByRole("table", { name: /Позиции DRAFT/ })).toContainText(
        "Неизвестно",
      );
      await expect(preview.getByRole("table", { name: "Отдельный RUB cash DRAFT" })).toContainText(
        "789,01 ₽",
      );
      await expect(preview.getByText(/Close заблокирован/)).toBeVisible();
      await expect(preview.getByText("money_semantics_unsupported")).toBeVisible();
      await expect(preview.getByRole("button", { name: "Закрыть месяц" })).toBeDisabled();
      await page.evaluate(() => {
        document.documentElement.style.zoom = "1.25";
      });
      await assertBounded(page);
      const account = preview.getByLabel("Брокерский счёт черновика");
      await account.focus();
      await expect(account).toBeFocused();
      const dir = path.resolve(".visual-audit", testInfo.project.name);
      fs.mkdirSync(dir, { recursive: true });
      await preview.screenshot({ path: path.join(dir, `ui-v2-capital-draft-${scene}-125.png`) });
      await account.selectOption("4");
      await expect(preview.getByText("Для этого счёта нет совместимого DRAFT.")).toBeVisible();
      await expect(preview.getByRole("table")).toHaveCount(0);
      const other = makeCapitalDraft(4);
      if (other.accepted.document) other.accepted.document.positions[0].ending_value = "4321.98";
      evidence.state.brokerMonths.push(other);
      await preview.getByRole("button", { name: "Обновить DRAFT" }).click();
      await expect(preview.getByText("4 321,98 ₽")).toBeVisible();
      await expect(preview.getByText("1 234,56 ₽")).toHaveCount(0);
      await expect(preview.getByText(/Счёт исключён из капитала/)).toBeVisible();
      await preview.getByRole("link", { name: "Источник и предупреждения месяца →" }).focus();
      await expect(
        preview.getByRole("link", { name: "Источник и предупреждения месяца →" }),
      ).toBeFocused();
      await preview.screenshot({
        path: path.join(dir, `ui-v2-capital-draft-${scene}-account-b-125.png`),
      });
      if (scene === "both") {
        const withdrawn = makeCapitalDraft(4);
        withdrawn.request_id = "synthetic-withdrawn-source";
        evidence.state.brokerMonths.push(withdrawn);
        await preview.getByRole("button", { name: "Обновить DRAFT" }).click();
        await preview.getByLabel("Исходная выписка черновика").selectOption(withdrawn.request_id);
        evidence.state.brokerMonths = evidence.state.brokerMonths.filter(
          (b) => b.request_id !== withdrawn.request_id,
        );
        await preview.getByRole("button", { name: "Обновить DRAFT" }).click();
        await expect(
          preview.getByText("Выбранная выписка DRAFT недоступна. Выбери другую исходную выписку."),
        ).toBeVisible();
        await expect(preview.getByRole("table")).toHaveCount(0);
        await preview.screenshot({
          path: path.join(dir, "ui-v2-capital-draft-withdrawn-source-125.png"),
        });
        await preview.getByLabel("Исходная выписка черновика").selectOption(other.request_id);
        await expect(preview.getByText("4 321,98 ₽")).toBeVisible();
        await expect(page.getByTestId("capital-net")).toHaveText("2 803 900 ₽");
      }
    }
    await assertBounded(page);
    await capture(page, testInfo, `ui-v2-capital-draft-${scene}-full`);
    expect(evidence.reads.every((r) => r.startsWith("GET "))).toBe(true);
    expect(evidence.unexpected).toEqual([]);
    expect(evidence.errors).toEqual([]);
  });
}

for (const width of [1440]) {
  test(`ui-v2 excluded source remains visible in Performance ${width}px @viewport-owned`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    const evidence = await installCapitalApi(page, "excluded");
    const explanation =
      "Источник сохранён; для затронутой исторической доходности требуется полное подтверждение.";
    await page.goto("/v2/capital");
    await expect(page.getByTestId("capital-performance-xirr")).toHaveCount(0);
    expect(evidence.reads.some((read) => read.includes("/api/performance"))).toBe(false);
    for (const scope of ["portfolio", "account"]) {
      await page.goto(
        `/v2/returns/account?diagnostics=performance&start=2031-05-31&end=2031-07-31&scope=${scope === "account" ? "account:3" : scope}`,
      );
      await expect(page.getByText(explanation)).toBeVisible();
      for (const metric of ["xirr", "twrr"]) {
        await expect(page.getByTestId(`performance-detail-${metric}`)).toContainText(
          "Исторические данные исключены из расчёта",
        );
        await expect(page.getByTestId(`performance-detail-${metric}`)).not.toContainText(
          /\d[,.]\d+%/,
        );
      }
      await capture(page, testInfo, `ui-v2-excluded-detail-${scope}-collapsed-${width}`);
      const expand = page.getByRole("button", { name: /Все причины/ });
      await expand.focus();
      await page.keyboard.press("Enter");
      await expect(page.getByRole("button", { name: "Скрыть полный список" })).toBeFocused();
      await expect(
        page.getByText("Выбери другую конечную дату либо открой отчёт из данных границы."),
      ).toBeVisible();
      await expect(page.getByText(explanation)).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
      ).toBe(true);
      await expect(page.getByText("mybroker_excluded_source_impact", { exact: true })).toHaveCount(
        0,
      );
      await capture(page, testInfo, `ui-v2-excluded-detail-${scope}-${width}`);
    }
    expect(evidence.errors).toEqual([]);
    expect(evidence.unexpected).toEqual([]);
  });
}

test("ui-v2 readiness candidates: missing coverage, ambiguity and keyboard Back @viewport-owned", async ({
  page,
}, testInfo) => {
  const evidence = await installCapitalApi(page, "readiness-missing");
  const path =
    "/v2/returns/account?diagnostics=performance&start=2031-05-31&end=2031-07-31&scope=portfolio";
  await page.goto(path);
  const table = page.getByTestId("performance-accounts-table");
  await expect(table.getByRole("row")).toHaveCount(3);
  const ambiguous = page.getByTestId("performance-account-row-3");
  await expect(ambiguous).toContainText("История участия отсутствует или неоднозначна");
  await expect(ambiguous).toContainText("недоступен");
  await expect(ambiguous.getByRole("cell").nth(1)).toHaveText("—");
  await expect(ambiguous.getByRole("cell").nth(2)).toHaveText("—");
  const mixed = page.getByTestId("performance-account-row-1");
  await expect(mixed).toContainText("частично доступен");
  await expect(mixed).toContainText("0,00%");
  await expect(page.getByTestId("performance-detail-xirr")).not.toContainText(/\d[,.]\d+%/);
  await expect(page.getByTestId("performance-composition-cash")).toContainText(
    "Список счетов денежной проверки не подтверждён",
  );
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-readiness-candidates");
  const open = ambiguous.getByRole("link", { name: "Открыть" });
  await open.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/v2\/returns\/account\?.*scope=account%3A3/);
  await expect(page.getByTestId("performance-detail-period")).toContainText("31.05.2031");
  await expect(page.getByTestId("performance-detail-period")).toContainText("31.07.2031");
  await expect(page.getByTestId("performance-detail-xirr")).not.toContainText(/\d[,.]\d+%/);
  await page.goBack();
  await expect(page).toHaveURL(path);
  await expect(page.getByTestId("performance-account-row-3")).toBeVisible();
  expect(evidence.reads.every((read) => read.startsWith("GET "))).toBe(true);
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 readiness empty catalogue: honest empty state @viewport-owned", async ({
  page,
}, testInfo) => {
  const evidence = await installCapitalApi(page, "readiness-empty");
  await page.goto(
    "/v2/returns/account?diagnostics=performance&start=2031-05-31&end=2031-07-31&scope=portfolio",
  );
  await expect(
    page.getByText("Каталог счетов пуст. Исторический состав расчёта не подтверждён."),
  ).toBeVisible();
  await expect(page.getByTestId("performance-accounts-table")).toHaveCount(0);
  await expect(page.getByTestId("performance-composition-membership")).not.toContainText(
    "Проблем нет",
  );
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-readiness-empty");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Capital desktop: closed composition, allocation and holdings stay bounded", async ({
  page,
}, testInfo) => {
  const evidence = await installCapitalApi(page);
  await page.goto("/v2/capital");
  await expect(page.getByRole("heading", { level: 1, name: "Портфель" })).toBeVisible();
  await expect(page.getByTestId("capital-net")).toHaveText("2 803 900 ₽");
  await page.getByRole("button", { name: /Ликвидный капитал/ }).click();
  await expect(page.getByTestId("capital-assets")).toHaveText("3 203 900 ₽");
  await expect(page.getByTestId("capital-debts")).toHaveText("−400 000 ₽");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("combobox", { name: "Отчётный месяц" })).toHaveValue(
    String(uiV2CapitalMonthId),
  );
  await expect(page.getByTestId("v2-report-context")).toContainText("Закрыт");
  await expect(page.getByTestId("capital-composition")).toHaveAttribute("data-point-count", "4");
  await expect(page.getByTestId("capital-change-list")).toHaveCount(0);
  for (const name of ["Состав портфеля", "Счета и позиции"]) {
    await expect(page.getByRole("heading", { level: 2, name })).toBeVisible();
  }
  await expect(page.getByTestId("capital-top-summary")).toBeVisible();
  await expect(page.getByTestId("capital-class-cash")).toContainText("803 900 ₽");
  await page.getByRole("button", { name: "По счетам", exact: true }).click();
  await expect(page.getByTestId("capital-bucket-unassigned_cash")).toContainText(
    "Деньги без привязки к счёту",
  );
  await expect(page.getByTestId("capital-holding-cash-702")).toContainText(
    "не входит в ликвидный капитал",
  );
  await expect(page.getByTestId("capital-pair-21")).toHaveCount(0);
  await expect(page.getByTestId("capital-pair-gap")).toHaveCount(0);
  await expect(page.getByTestId("capital-pair-22")).toHaveCount(0);
  await expect(page.getByTestId("capital-performance-bridge")).toHaveCount(0);
  expect(evidence.reads.some((read) => read.includes("/api/performance"))).toBe(false);
  await expect(page.getByText("Разница: капитал − ипотека")).toBeVisible();
  const chart = page.getByTestId("capital-composition");
  const bars = chart.locator(".recharts-bar");
  // Fixture order follows the server. Check the semantic SVG fills independently
  // of the production mapping, then compare the rendered legend in each theme.
  const palette = [
    ["Деньги", "--c-cash"],
    ["Депозиты", "--c-dep"],
    ["Акции", "--c-stock"],
    ["Облигации", "--c-bond"],
    ["Золото", "--c-gold"],
  ] as const;
  await expect(bars).toHaveCount(palette.length);
  await expect(bars.first()).toBeVisible();
  const readPalette = async () => {
    const colors = [];
    for (const [index, [label, token]] of palette.entries()) {
      const icon = chart
        .locator(".recharts-legend-item")
        .filter({ hasText: label })
        .locator("svg path");
      await expect(icon).toHaveAttribute("fill", `var(${token})`);
      const color = await icon.evaluate((el) => getComputedStyle(el).fill);
      const marks = bars.nth(index).locator("[data-chart-mark]");
      if (await marks.count()) await expect(marks.first()).toHaveCSS("fill", color);
      colors.push(color);
    }
    expect(new Set(colors).size).toBe(palette.length);
    return colors;
  };
  const light = await readPalette();
  await page.getByRole("button", { name: "Тёмная тема" }).click();
  await expect(page.locator("html")).toHaveCSS("color-scheme", "dark");
  const dark = await readPalette();
  for (const [index, [label]] of palette.entries())
    expect(dark[index], label).not.toBe(light[index]);
  await page.getByRole("button", { name: "Светлая тема" }).click();
  await expect(page.getByText("164,9%", { exact: false })).toBeVisible();
  await expect(page.getByRole("link", { name: /Доли, выплаты и погашения/ })).toHaveAttribute(
    "href",
    `/v2/capital/allocation?month=${uiV2CapitalMonthId}`,
  );
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-capital-desktop");
  expect(evidence.reads.every((read) => read.startsWith("GET "))).toBe(true);
  expect(evidence.reads.some((read) => read.includes("forecast_version=v1"))).toBe(true);
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("@viewport-owned ui-v2 Capital groups fit 720px at desktop widths and zoom", async ({
  page,
}, testInfo) => {
  const evidence = await installCapitalApi(page);
  await page.goto("/v2/capital");
  await page.getByRole("button", { name: "По счетам", exact: true }).click();
  await expect(page.getByTestId("capital-bucket-account:3")).toBeVisible();
  const panel = page.getByTestId("capital-panel-capital-holdings-title");
  await panel.evaluate((element) => {
    element.style.maxWidth = "720px";
  });
  for (const [width, zoom] of [
    [1024, 1],
    [1280, 1],
    [1280, 1.25],
    [1440, 1],
    [1440, 1.25],
    [1920, 1],
    [1920, 1.25],
  ]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.evaluate((value) => {
      document.documentElement.style.zoom = String(value);
    }, zoom);
    for (const mode of ["По счетам", "По классам"]) {
      await panel.getByRole("button", { name: mode, exact: true }).click();
      for (const group of await panel.getByTestId("capital-holding-group").all()) {
        const toggle = group.locator('button[aria-expanded="false"]:enabled').first();
        if (await toggle.count()) await toggle.click();
      }
      const overflow = await panel.evaluate(
        (element) =>
          [...element.querySelectorAll("button, th, td")].filter(
            (row) => row.scrollWidth > row.clientWidth + 1,
          ).length,
      );
      expect(overflow).toBe(0);
      await expect(page.getByTestId("capital-net")).toHaveText("2 803 900 ₽");
      await assertBounded(page);
    }
    await capture(page, testInfo, `capital-${width}-${zoom}`);
  }
  await page.setViewportSize({ width: 1280, height: 1000 });
  const longLabel = "СинтетическийСчёт".repeat(5).slice(0, 80);
  await page.goto(
    `/v2/capital?${new URLSearchParams({ holding_kind: "account", holding_value: "account:3", holding_label: longLabel })}`,
  );
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  await expect(page.getByText(`Фильтр: ${longLabel}`, { exact: true })).toBeVisible();
  await expect(page.getByTestId("capital-holding-position-501")).toBeVisible();
  await assertBounded(page);
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Capital partial coverage keeps the known net", async ({ page }, testInfo) => {
  const evidence = await installCapitalApi(page, "coverage");
  await page.goto("/v2/capital");
  await expect(page.getByTestId("capital-net")).toHaveText("2 803 900 ₽");
  await expect(page.getByTestId("portfolio-coverage-note")).toContainText(
    "Частично: нет снимка счёта: Синтетический старый вклад",
  );
  await assertBounded(page);
  await capture(page, testInfo, "issue-538-capital-partial");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 Capital desktop long values: allocation filters stay operable", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Unique desktop evidence captured once");
  const evidence = await installCapitalApi(page);
  if (!evidence.state.comparison.current)
    throw new Error("Synthetic comparison has no current report");
  evidence.state.comparison.current.liquid_capital_net.amount = "9876543210123.45";
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/v2/capital");
  await expect(page.getByTestId("capital-net")).toContainText("9 876 543 210 123 ₽");
  await expect(page.getByTestId("capital-net")).toHaveAttribute("title", /123,45/);
  const stocks = page.getByTestId("capital-class-stock").getByRole("button");
  await stocks.focus();
  await page.keyboard.press("Enter");
  await expect(stocks).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByTestId("capital-holding-position-501")).toBeVisible();
  await expect(page.getByTestId("capital-holding-position-502")).not.toBeVisible();
  await page.getByRole("button", { name: "По счетам", exact: true }).click();
  await page.getByTestId("capital-bucket-account:3").getByRole("button").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("capital-holding-position-502")).toBeVisible();
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-capital-desktop-long-values");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

for (const scene of ["no-closed", "first-closed", "zero", "partial"] as const) {
  test(`ui-v2 Capital state ${scene}: honest partial result`, async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== "1440x900", "State evidence captured once");
    const evidence = await installCapitalApi(page, scene);
    await page.goto("/v2/capital");
    if (scene === "no-closed") {
      await expect(page.getByRole("heading", { name: "Закрой первый отчёт" })).toBeVisible();
      await expect(page.getByTestId("capital-net")).toHaveCount(0);
    } else if (scene === "zero") {
      await expect(page.getByTestId("capital-net")).toHaveText("0 ₽");
      await expect(page.getByTestId("capital-class-cash")).toHaveCount(0);
      await page.getByRole("button", { name: /Ликвидный капитал/ }).click();
      await expect(page.getByTestId("capital-assets")).toHaveText("0 ₽");
      await page.keyboard.press("Escape");
      await expect(page.locator("dialog").filter({ hasText: "Крупнейшие позиции" })).toBeHidden();
      await expect(page.getByTestId("capital-panel-capital-holdings-title")).not.toContainText(
        "100%",
      );
    } else {
      await expect(page.getByTestId("capital-net")).toBeVisible();
      if (scene === "first-closed") {
        await expect(page.getByTestId("capital-composition")).toHaveAttribute(
          "data-point-count",
          "1",
        );
        await expect(page.getByTestId("capital-change-list")).toHaveCount(0);
      }
      if (scene === "partial") {
        await expect(page.getByText("Данные временно недоступны").first()).toBeVisible();
        await expect(page.getByTestId("capital-composition")).toBeVisible();
        for (const group of await page.getByTestId("capital-holding-group").all()) {
          const toggle = group.locator('button[aria-expanded="false"]:enabled').first();
          if (await toggle.count()) await toggle.click();
        }
        await expect(page.getByTestId("capital-holding-cash-701")).toBeVisible();
        await expect(page.getByTestId("capital-holding-deposit-601")).toBeVisible();
        await expect(page.getByTestId("capital-holding-position-501")).toHaveCount(0);
        await expect(page.getByTestId("capital-pair-21")).toHaveCount(0);
      }
    }
    await assertBounded(page);
    await capture(page, testInfo, `ui-v2-capital-${scene}`);
    expect(evidence.unexpected).toEqual([]);
    expect(evidence.errors).toEqual([]);
  });
}

test("ui-v2 Capital interactions: filters, windows and native navigation preserve semantics", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Interaction proof once");
  const evidence = await installCapitalApi(page);
  await page.goto(`/v2/capital?month=${uiV2CapitalPreviousMonthId}&step=actual_payouts`);
  await expect(page.getByTestId("capital-net")).toBeVisible();
  const month = page.getByRole("combobox", { name: "Отчётный месяц" });
  await expect(month).toHaveValue(String(uiV2CapitalPreviousMonthId));
  await month.selectOption(String(uiV2CapitalMonthId));
  await page.getByRole("button", { name: "3 мес" }).click();
  await expect(page.getByTestId("capital-composition")).toHaveAttribute("data-point-count", "2");
  await page.getByTestId("capital-class-stock").getByRole("button").click();
  await expect(page.getByTestId("capital-class-stock").getByRole("button")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(page.getByTestId("capital-holding-position-501")).toBeVisible();
  await page.getByRole("button", { name: "По счетам", exact: true }).click();
  await expect(page.getByTestId("capital-holding-deposit-601")).not.toBeVisible();
  await page.getByTestId("capital-bucket-account:1").getByRole("button").click();
  await expect(page.getByTestId("capital-holding-deposit-601")).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Открыть этот раздел в предыдущем интерфейсе →" }),
  ).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Обзор", exact: true })).toHaveAttribute(
    "href",
    "/v2",
  );
  await expect(page.getByRole("link", { name: "Портфель" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-capital-interactions");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

/* ------------------------------------------------------------------ *
 * Contextual report history / archive (#427).
 * Synthetic fixtures only: no owner runtime, no provider, read-only GET.
 * ------------------------------------------------------------------ */

type ReportsScene =
  | "archive"
  | "no-closed"
  | "first-closed"
  | "money-error"
  | "report"
  | "report-partial"
  | "report-coverage"
  | "report-older-than-window";

/** 2030-12: older than the latest twelve CLOSED reports (2031-01 … 2031-12). */
const olderReportId = uiV2LongHistoryFirstMonthId + 11;

async function installReportsApi(page: Page, scene: ReportsScene = "archive") {
  const report = scene === "report" || scene === "report-partial" || scene === "report-coverage";
  const olderThanWindow = scene === "report-older-than-window";
  const long = olderThanWindow ? makeUiV2LongHistory({ count: 24 }) : null;
  const rowMonthId = olderThanWindow ? olderReportId : uiV2CapitalPreviousMonthId;
  const months =
    long !== null
      ? long.months
      : scene === "no-closed"
        ? [uiV2Months[1]]
        : scene === "first-closed"
          ? [uiV2Months[0], uiV2Months[1]]
          : uiV2ArchiveMonths;
  const state = {
    monthsError: false,
    compositionError: scene === "money-error",
    riskError: scene === "report-partial",
    instrumentsError: scene === "report-partial",
    composition:
      long !== null ? long.history : report ? makeUiV2CapitalHistory() : makeUiV2ArchiveHistory(),
    risk: makeUiV2RiskAllocation({ monthId: rowMonthId }),
    cash: makeUiV2Cash({ monthId: rowMonthId }),
    deposits: makeUiV2Deposits({ monthId: rowMonthId }),
    positions: makeUiV2Positions({ monthId: rowMonthId }),
  };
  if (scene === "report-coverage") {
    const selected = state.composition.points.find(
      (point) => point.reporting_month_id === rowMonthId,
    );
    if (!selected) throw new Error("Missing selected report fixture");
    selected.portfolio_source_coverage = {
      status: "partial",
      reason_codes: ["active_account_snapshot_missing"],
      missing_account_ids: [2],
    };
  }
  const unexpected: string[] = [];
  const reads: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (!["127.0.0.1", "localhost"].includes(url.hostname))
      unexpected.push(`external: ${url.origin}`);
  });
  await page.route("**/api/**", async (route) => {
    if (await fulfillMonthPlate(route)) return;
    if (await fulfillSalaryRead(route)) return;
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
      json = months;
      status = state.monthsError ? 503 : 200;
    } else if (url.pathname === "/api/analytics/capital-composition") {
      json = state.composition;
      status = state.compositionError ? 503 : 200;
    } else if (url.pathname === "/api/analytics/total-income") {
      json = totalIncomeFixture(Number(url.searchParams.get("month_id") ?? 91));
    } else if (url.pathname === "/api/analytics/passive-income") {
      json = makeUiV2PassiveHistory();
    } else if (url.pathname === "/api/analytics/risk-allocation") {
      json = state.risk;
      status = state.riskError ? 503 : 200;
    } else if (url.pathname === "/api/cash-balances") {
      json = state.cash;
    } else if (url.pathname === "/api/deposits") {
      json = state.deposits;
    } else if (url.pathname === "/api/positions") {
      json = state.positions;
    } else if (url.pathname === "/api/accounts") {
      json = uiV2Accounts;
    } else if (url.pathname === "/api/instruments") {
      json = uiV2Instruments;
      status = state.instrumentsError ? 503 : 200;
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
  return { errors, reads, state, unexpected };
}

test("ui-v2 reports archive desktop: year groups, gaps and the current report stay bounded", async ({
  page,
}, testInfo) => {
  const evidence = await installReportsApi(page);
  await page.goto("/v2/reports");
  await expect(page.getByRole("heading", { level: 1, name: "Все месяцы" })).toBeVisible();
  await expect(page.getByTestId("reports-row-91")).toContainText("Закрыт");
  await expect(page.getByTestId("reports-row-91")).toContainText("2 803 900 ₽");
  await expect(page.getByTestId("reports-row-90")).toContainText("2 761 300 ₽");
  await expect(page.getByTestId("reports-row-90")).toContainText("15 600 ₽");
  await expect(page.getByTestId("reports-row-12")).toContainText("Черновик");
  await expect(page.getByTestId("reports-row-87")).toContainText("Ноябрь 2030");
  await expect(
    page.getByTestId("reports-row-91").getByRole("link", { name: "Открыть" }),
  ).toHaveAttribute("href", "/v2/close?month=91");
  const archiveLayout = await page.getByTestId("reports-row-91").evaluate((row) => {
    const cells = Array.from(row.children).map((cell) => cell.getBoundingClientRect());
    const action = row.querySelector("td:last-child a")?.getBoundingClientRect();
    return {
      cellCount: cells.length,
      tableLayout: getComputedStyle(row.closest("table") as HTMLTableElement).tableLayout,
      actionGap: action && cells.at(-2) ? action.left - cells.at(-2).right : -1,
      widths: cells.map((cell) => cell.width),
    };
  });
  expect(archiveLayout.cellCount).toBe(5);
  expect(archiveLayout.tableLayout).toBe("fixed");
  expect(archiveLayout.actionGap).toBeGreaterThanOrEqual(12);
  expect(archiveLayout.widths.every((width) => width > 0)).toBe(true);
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-reports-archive-desktop");
  expect(evidence.reads.every((read) => read.startsWith("GET "))).toBe(true);
  // The list reuses the same capital and passive income readers as the overview.
  expect([...new Set(evidence.reads.map((read) => read.split(" ")[1]))].sort()).toEqual([
    "/api/analytics/capital-composition",
    "/api/analytics/passive-income?reporting_month_id=91",
    "/api/months",
  ]);
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("@viewport-owned ui-v2 months table fits 720px at desktop widths and zoom", async ({
  page,
}, testInfo) => {
  const evidence = await installReportsApi(page);
  await page.goto("/v2/data/months");
  await expect(page.getByTestId("reports-row-91")).toContainText("2 803 900 ₽");
  const table = page.getByTestId("months-table");
  await table.evaluate((element) => {
    element.parentElement!.style.maxWidth = "720px";
  });
  for (const [width, zoom] of [
    [1024, 1],
    [1280, 1],
    [1280, 1.25],
    [1440, 1],
    [1440, 1.25],
    [1920, 1],
    [1920, 1.25],
  ]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.evaluate((value) => {
      document.documentElement.style.zoom = String(value);
    }, zoom);
    const overflow = await table.evaluate(
      (element) =>
        [...element.querySelectorAll("th, td")].filter(
          (cell) => cell.scrollWidth > cell.clientWidth + 1,
        ).length,
    );
    expect(overflow).toBe(0);
    await expect(page.getByTestId("reports-row-90")).toContainText("15 600 ₽");
    await assertBounded(page);
    await capture(page, testInfo, `months-${width}-${zoom}`);
  }
  expect(evidence.errors).toEqual([]);
  expect(evidence.unexpected).toEqual([]);
});

test("ui-v2 Portfolio loading waits for reads and recovers a failed catalogue @viewport-owned", async ({
  page,
}, info) => {
  const home = await installApi(page);
  await page.goto("/v2");
  await expect(page.getByTestId("v2-capital")).toBeVisible();
  const evidence = await installCapitalApi(page);
  const slow = new Set([
    "/api/accounts",
    "/api/positions",
    "/api/deposits",
    "/api/analytics/risk-allocation",
    "/api/owner-reference/savings/91",
    "/api/returns/investment-results",
  ]);
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(
    (url) => slow.has(url.pathname),
    async (route) => {
      await gate;
      await route.fallback();
    },
  );
  await page.getByRole("link", { name: "Портфель", exact: true }).click();
  const table = page.getByRole("region", { name: "Счета и позиции" });
  const head = page.getByRole("region", { name: "Главные показатели капитала" });
  const retry = page.getByRole("button", { name: "Повторить", exact: true });
  await expect(table).toContainText("Загружаем счета и позиции");
  await expect(head).toContainText("Загружаем резерв");
  await expect(head).toContainText("Загружаем позиции");
  await expect(page.getByTestId("capital-net")).toHaveText("2 803 900 ₽");
  await expect(page.getByTestId("capital-composition")).toBeVisible();
  await expect(page.locator("#v2-main")).not.toContainText(
    /нет строк|недоступны|Нет данных о позициях|Нет подтверждённого остатка/,
  );
  await expect(retry).toHaveCount(0);
  await expect(table.getByRole("button")).toHaveCount(0);
  for (const width of [1440, 1280, 1024]) {
    await page.setViewportSize({ width, height: 900 });
    await assertBounded(page);
    await page.screenshot({
      path: info.outputPath(`loading-${width}.png`),
      animations: "disabled",
    });
  }
  release();
  await expect(page.getByTestId("capital-class-stock").getByRole("link")).toHaveCount(2);
  await expect(head).toContainText("Нет подтверждённого остатка");
  const top = head.getByRole("button", { name: /Крупнейшая позиция/ });
  await expect(top).toContainText("топ-5");
  await top.press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(top).toBeFocused();
  await expect(retry).toHaveCount(0);

  await page.setViewportSize({ width: 1280, height: 900 });
  evidence.state.instrumentsError = true;
  await page.reload();
  await expect(retry).toHaveCount(1);
  await expect(table.getByText("Справочник инструментов")).toBeVisible();
  await expect(page.getByTestId("capital-class-cash")).toContainText("803 900 ₽");
  await expect(page.getByTestId("capital-holding-position-501")).toHaveCount(0);
  evidence.state.instrumentsError = false;
  await retry.click();
  await expect(page.getByTestId("capital-holding-position-501")).toHaveCount(1);
  await expect(retry).toHaveCount(0);
  await page.screenshot({
    path: info.outputPath("recovered.png"),
    fullPage: true,
    animations: "disabled",
  });
  let finish!: () => void;
  const historical = new Promise<void>((resolve) => {
    finish = resolve;
  });
  await page.route(
    (url) => url.pathname.startsWith("/api/"),
    async (route) => {
      await historical;
      await route.fallback();
    },
  );
  const month = page.getByRole("combobox", { name: "Отчётный месяц" });
  await month.selectOption("90");
  await expect(page.getByTestId("capital-net")).toHaveText("2 761 300 ₽");
  await expect(table).toContainText("Загружаем счета и позиции");
  await expect(page.getByTestId("capital-holding-position-501")).toHaveCount(0);
  await expect(head).not.toContainText(/2 803 900|24,7%|Нет подтверждённого остатка/);
  await expect(head).toContainText("Загружаем позиции");
  await expect(retry).toHaveCount(0);
  await page.goBack();
  finish();
  await expect(month).toHaveValue("91");
  await expect(page.getByTestId("capital-net")).toHaveText("2 803 900 ₽");
  await expect(page.getByTestId("capital-holding-position-501")).toHaveCount(1);
  await expect(retry).toHaveCount(0);
  expect([...home.errors, ...evidence.errors, ...home.unexpected, ...evidence.unexpected]).toEqual(
    [],
  );
});

test.describe("ui-v2 Capital snapshot @viewport-owned", () => {
  test.use({ hasTouch: true });
  test("uses the same class data for pointer, keyboard, touch and Back", async ({ page }, info) => {
    test.setTimeout(60000);
    const evidence = await installCapitalApi(page);
    await page.goto("/v2/capital?month=91");
    await page.getByRole("button", { name: "На дату", exact: true }).press("Enter");
    const panel = page.getByTestId("capital-snapshot");
    const legend = panel.getByRole("group", { name: "Показать позиции по классу" });
    const stocks = legend.getByRole("button", { name: /Акции/ });
    const sectors = panel.locator("circle");
    await expect(sectors).toHaveCount(4);
    for (const width of [1280, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      for (const theme of ["light", "dark"]) {
        await page.emulateMedia({ reducedMotion: theme === "light" ? "no-preference" : "reduce" });
        if (theme === "dark") await page.getByRole("button", { name: "Тёмная тема" }).click();
        await expect(stocks).toContainText("610 000 ₽");
        await expect(stocks).toContainText("19,0%");
        await expect(page.getByTestId("capital-class-stock")).toContainText("19,0%");
        await stocks.hover();
        await expect(sectors.nth(2)).toHaveAttribute("stroke-width", "30");
        await expect(sectors.nth(2)).toHaveCSS(
          "stroke",
          await stocks.locator("i").evaluate((el) => getComputedStyle(el).backgroundColor),
        );
        if (theme === "dark") await expect(sectors.first()).toHaveCSS("transition-duration", "0s");
        else await expect(sectors.first()).not.toHaveCSS("transition-duration", "0s");
        await page.mouse.move(1, 1);
        await stocks.focus();
        await page.keyboard.press("ArrowLeft");
        await expect(legend.getByRole("button", { name: /Депозиты/ })).toBeFocused();
        await expect(sectors.nth(1)).toHaveAttribute("stroke-width", "30");
        await page.keyboard.press("Escape");
        await expect(sectors.nth(1)).toHaveAttribute("stroke-width", "25");
        await assertBounded(page);
        await page.screenshot({
          path: info.outputPath(`composition-${width}-${theme}.png`),
          animations: "disabled",
        });
        if (theme === "dark") await page.getByRole("button", { name: "Светлая тема" }).click();
      }
    }
    await stocks.press("Enter");
    await expect(page.getByRole("heading", { name: "Счета и позиции" })).toBeFocused();
    await expect(page.getByTestId("capital-holding-position-501")).toBeVisible();
    await expect(page.getByTestId("capital-holding-position-502")).toHaveCount(0);
    await page.goBack();
    await expect(stocks).toHaveAttribute("aria-pressed", "false");
    // Back can leave the holdings in view. Wait for the ring and tap the painted
    // cash arc 45° clockwise from the top, relative to the circle's own bounds.
    const ring = panel.locator("svg");
    await ring.scrollIntoViewIfNeeded();
    await expect(ring).toBeInViewport({ ratio: 1 });
    const cash = sectors.first();
    const position = await cash.evaluate((circle) => {
      const { width, height } = circle.getBoundingClientRect();
      return { x: (width / 2) * (1 + Math.SQRT1_2), y: (height / 2) * (1 - Math.SQRT1_2) };
    });
    await expect
      .poll(() =>
        cash.evaluate((circle, { x, y }) => {
          const rect = circle.getBoundingClientRect();
          return document.elementFromPoint(rect.left + x, rect.top + y) === circle;
        }, position),
      )
      .toBe(true);
    await cash.tap({ position });
    await expect(page.getByText("Фильтр: Деньги")).toBeVisible();
    await page.goBack();
    await expect(page.getByText("Фильтр: Деньги")).toHaveCount(0);
    await legend.getByRole("button", { name: /Облигации/ }).tap();
    await expect(page.getByTestId("capital-holding-position-502")).toBeVisible();
    await page.reload();
    await expect(page.getByText("Фильтр: Облигации")).toBeVisible();
    const archive = page.getByRole("button", { name: /Закрытые и пустые позиции/ });
    await archive.press("Space");
    await expect(page.getByRole("row", { name: /Север/ })).toHaveCount(2);
    await page.getByRole("button", { name: "По счетам" }).click();
    await expect(archive).toHaveAttribute("aria-expanded", "true");
    await page.reload();
    await expect(archive).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByRole("row", { name: /Север/ })).toHaveCount(2);
    await page.screenshot({ path: info.outputPath("composition-archive.png"), fullPage: true });
    evidence.state.riskError = true;
    await page.reload();
    const failed = page.getByTestId("capital-panel-capital-composition-title");
    await expect(failed.getByRole("alert")).toBeVisible();
    evidence.state.riskError = false;
    await failed.getByRole("button", { name: "Повторить" }).click();
    await expect(sectors).toHaveCount(4);
    evidence.state.risk.portfolio_source_coverage = {
      status: "partial",
      reason_codes: ["active_account_snapshot_missing"],
      missing_account_ids: [3],
    };
    await page.reload();
    await expect(panel).toContainText("Полная база долей неизвестна");
    await expect(sectors).toHaveCount(0);
    await expect(panel).not.toContainText("%");
    await expect(stocks).toContainText("610 000 ₽");
    const largest = page.getByRole("button", { name: /Крупнейшая позиция/ });
    await expect(largest).toContainText("Известная часть");
    await expect(largest).toContainText("790 000 ₽");
    await expect(largest).not.toContainText("%");
    await page.screenshot({ path: info.outputPath("composition-partial.png") });
    await largest.press("Enter");
    const details = page.getByRole("dialog", { name: "Крупнейшие позиции" });
    await expect(details).toContainText("Полная база долей неизвестна");
    await expect(details).toContainText("1 400 000 ₽");
    await expect(details).not.toContainText("%");
    await page.screenshot({ path: info.outputPath("largest-partial.png") });
    expect(evidence.unexpected).toEqual([]);
    expect(evidence.errors).toEqual([]);
    expect(evidence.reads.every((read) => read.startsWith("GET "))).toBeTruthy();
  });
});

test("ui-v2 Portfolio composition shows both periods, reserve, annual bridge and exact report @viewport-owned", async ({
  page,
}, info) => {
  test.setTimeout(60000);
  const evidence = await installCapitalApi(page);
  await page.route("**/api/owner-reference/savings/91", (route) =>
    route.fulfill({
      json: {
        as_of: "2031-07-31",
        records: [
          {
            deposit_id: 601,
            account_id: 1,
            purpose: "liquid_reserve",
            access: "immediate",
            balance_kopecks: "8321901",
          },
          {
            deposit_id: 604,
            account_id: 1,
            purpose: "obligation",
            access: "immediate",
            free_after_obligation_kopecks: "82500",
          },
        ],
      },
    }),
  );
  const rub = (value: number) => ({ amount: value.toFixed(2), currency: "RUB" });
  function period(months: number, offset = 0) {
    const sum = months * 220;
    const closing = 2803900 - offset * 220;
    const date = (n: number) => new Date(Date.UTC(2031, 7 - n, 0)).toISOString().slice(0, 10);
    const inputs = {
      earned: rub(400 * months),
      cashback: rub(0),
      other_income: rub(0),
      expenses: rub(300 * months),
      personal_savings: rub(100 * months),
      passive_income: rub(150 * months),
      market: rub(-30 * months),
      gold: rub(0),
      assets_known: rub(120 * months),
      valuation_difference: null,
      unexplained: rub(0),
      debt_effect: rub(0),
    };
    const report = { amounts: inputs, limitations: [], first_ahead: null };
    return {
      months,
      start_date: date(offset + months),
      end_date: date(offset),
      start: rub(closing - sum),
      end: rub(closing),
      change: rub(sum),
      report,
      diary: {
        ...report,
        amounts: {
          ...inputs,
          expenses: rub(305 * months),
          personal_savings: rub(95 * months),
          unexplained: rub(5 * months),
        },
      },
      seen_only_at_start: null,
      seen_only_at_end: null,
    };
  }
  await page.route("**/api/analytics/capital-growth-history?*", (route) =>
    route.fulfill({
      json: {
        reporting_month_id: 91,
        points: Array.from({ length: 12 }, (_, i) => period(1, 11 - i)),
        windows: [period(6), period(12)],
        boundary: "first_snapshot",
        comparable_months: 12,
      },
    }),
  );
  await page.goto("/v2/capital?month=91");
  const reserve = page.getByRole("button", { name: /Доступно сразу/ });
  await expect(reserve).toContainText("84 044");
  await reserve.press("Enter");
  await expect(page.getByRole("dialog")).toContainText(/83\s219,01/);
  await page.keyboard.press("Escape");
  await expect(reserve).toBeFocused();
  const stock = page.getByTestId("capital-class-stock");
  await expect(stock.getByRole("link")).toHaveCount(2);
  const tabs = page.getByRole("navigation", { name: "Разделы портфеля" });
  for (const [index, months] of [1, 12].entries()) {
    await expect(stock.getByRole("link").nth(index)).toHaveAttribute(
      "href",
      `/v2/returns?view=results&month=91&months=${months}&asset_class=stock`,
    );
  }
  await stock.getByRole("button").click();
  await expect(page.getByTestId("capital-holding-position-501")).toBeVisible();
  await page.getByRole("button", { name: "Доли", exact: true }).click();
  await expect(page.getByRole("button", { name: "Доли", exact: true })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  const composition = page.getByRole("group", { name: "Состав по месяцам" });
  await page.emulateMedia({ reducedMotion: "reduce" });
  const segment = page.getByTestId("capital-composition").locator("[data-chart-mark]").first();
  await expect(segment).toHaveCSS("transition-duration", "0s");
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await expect(segment).not.toHaveCSS("transition-duration", "0s");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await composition.getByRole("button").last().focus();
  await expect(page.getByRole("tooltip")).toContainText("Капитал нетто");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("tooltip")).not.toBeVisible();
  await page.getByRole("button", { name: "Суммы", exact: true }).click();
  await page.screenshot({
    path: info.outputPath("composition.png"),
    animations: "disabled",
    fullPage: true,
  });
  await tabs.getByRole("link", { name: "Изменение" }).click();
  await expect(page.getByRole("combobox", { name: "Отчётный месяц" })).toHaveValue("91");
  await expect(page.getByRole("button", { name: "6 мес.", exact: true })).toBeInViewport();
  await expect(tabs).toBeInViewport();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  await page.screenshot({ path: info.outputPath("change-from-tab.png"), animations: "disabled" });
  await page.getByRole("button", { name: "12 мес.", exact: true }).click();
  const contribution = page.getByRole("group", { name: "Вклад по месяцам" });
  await expect(contribution.getByRole("button")).toHaveCount(12);
  await page.getByRole("button", { name: "С дневником", exact: true }).click();
  await expect(page.getByTestId("capital-unexplained")).toContainText("+60 ₽");
  const bridge = page.getByRole("group", { name: "Вклад в изменение капитала" });
  const opening = bridge.getByRole("button").first();
  await opening.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("2 801 260");
  await page.keyboard.press("Escape");
  await expect(opening).toBeFocused();
  const firstMark = page.locator("[data-chart-mark]").first();
  const lastMark = contribution.locator("[data-chart-mark]").last();
  for (const el of [firstMark, lastMark]) await expect(el).toHaveCSS("transition-duration", "0s");
  await page.emulateMedia({ reducedMotion: "no-preference" });
  for (const el of [firstMark, lastMark])
    await expect(el).not.toHaveCSS("transition-duration", "0s");
  await page.emulateMedia({ reducedMotion: "reduce" });
  const july = contribution.getByRole("button").last();
  await july.focus();
  await expect(page.getByRole("tooltip")).toContainText("Накопления");
  await july.press("Enter");
  await expect(july).toHaveAttribute("aria-pressed", "true");
  await july.press("Enter");
  await expect(july).toHaveAttribute("aria-pressed", "false");
  await page.getByRole("button", { name: "Тёмная тема" }).click();
  await expect(page.locator("html")).toHaveCSS("color-scheme", "dark");
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
  await page.screenshot({
    path: info.outputPath("change-dark.png"),
    animations: "disabled",
    fullPage: true,
  });
  await tabs.getByRole("link", { name: "Состав" }).click();
  await expect(page.getByTestId("capital-holding-position-501")).toBeVisible();
  await page.getByRole("combobox", { name: "Отчётный месяц" }).selectOption("90");
  await expect(page.getByTestId("capital-net")).toHaveText("2 761 300 ₽");
  await tabs.getByRole("link", { name: "Изменение" }).click();
  await expect(page.getByRole("combobox", { name: "Отчётный месяц" })).toHaveValue("90");
  await expect(tabs.getByRole("link", { name: "Доходность" })).toHaveAttribute(
    "href",
    "/v2/returns?view=results&month=90",
  );
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("issue 538 archive keeps a known subtotal beside its source coverage", async ({
  page,
}, testInfo) => {
  const evidence = await installReportsApi(page);
  const selected = evidence.state.composition.points.find(
    (point) => point.reporting_month_id === uiV2CapitalPreviousMonthId,
  );
  if (!selected) throw new Error("Missing archive fixture point");
  selected.portfolio_source_coverage = {
    status: "partial",
    reason_codes: ["active_account_snapshot_missing"],
    missing_account_ids: [2, 3],
  };
  await page.goto("/v2/reports");
  const row = page.getByTestId(`reports-row-${uiV2CapitalPreviousMonthId}`);
  await expect(row).toContainText("2 761 300 ₽");
  await expect(row).toContainText("неполный");
  await expect(page.getByText(/Неполный капитал — итог известных записей/)).toHaveCount(1);
  const overlap = await row.evaluate((element) => {
    const cells = element.querySelectorAll("td");
    return cells[1].scrollWidth > cells[1].clientWidth + 1;
  });
  expect(overlap).toBe(false);
  await assertBounded(page);
  await capture(page, testInfo, "issue-538-archive-partial");
  expect(evidence.errors).toEqual([]);
  expect(evidence.unexpected).toEqual([]);
});

for (const scene of ["no-closed", "first-closed", "money-error"] as const) {
  test(`ui-v2 reports archive state ${scene}: honest partial result`, async ({
    page,
  }, testInfo) => {
    test.skip(testInfo.project.name !== "1440x900", "State evidence captured once");
    const evidence = await installReportsApi(page, scene);
    await page.goto("/v2/reports");
    if (scene === "no-closed") {
      await expect(page.getByTestId("reports-row-12")).toContainText("Черновик");
      await expect(page.getByTestId("reports-row-91")).toHaveCount(0);
    } else if (scene === "first-closed") {
      await expect(page.getByTestId("reports-row-91")).toContainText("2 803 900 ₽");
      await expect(page.getByText("отчёта нет")).toHaveCount(0);
    } else {
      await expect(page.getByText(/Часть сумм недоступна/)).toBeVisible();
      await expect(page.getByTestId("months-table")).not.toContainText("2 761 300 ₽");
    }
    await assertBounded(page);
    await capture(page, testInfo, `ui-v2-reports-archive-${scene}`);
    expect(evidence.unexpected).toEqual([]);
    expect(evidence.errors).toEqual([]);
  });
}

test("ui-v2 historical report desktop: context, values and place in history stay bounded", async ({
  page,
}, testInfo) => {
  const evidence = await installReportsApi(page, "report");
  await page.goto(`/v2/reports/${uiV2CapitalPreviousMonthId}`);
  await expect(page.getByRole("heading", { level: 1, name: "Исторический отчёт" })).toBeVisible();
  await expect(page.getByTestId("v2-report-context")).toHaveAttribute("data-context", "historical");
  await expect(page.getByTestId("v2-report-context")).toContainText("Май 2031");
  await expect(page.getByTestId("v2-report-context")).toContainText("Снимок 31.05.2031");
  await expect(page.getByTestId("report-net")).toHaveText("2 761 300 ₽");
  await expect(page.getByTestId("report-assets")).toHaveText("3 151 300 ₽");
  await expect(page.getByTestId("report-debts")).toHaveText("−390 000 ₽");
  await expect(page.getByTestId("report-class-cash")).toContainText("751 300 ₽");
  await expect(page.getByTestId("report-history")).toBeVisible();
  await expect(page.locator('[data-highlight-key="2031-05"]')).toHaveCount(1);
  await expect(page.getByTestId("report-neighbour-previous")).toHaveAttribute(
    "href",
    "/v2/reports/89",
  );
  await expect(page.getByTestId("report-neighbour-next")).toHaveAttribute("href", "/v2/reports/91");
  await expect(page.getByRole("heading", { name: "Где изменились суммы" })).toHaveCount(0);
  await expect(
    page.getByText(/Поздние цены, остатки и позиции никогда не подставляются/),
  ).toBeVisible();
  await expect(page.getByTestId("report-holding-deposit-601")).toBeVisible();
  await expect(page.getByTestId("report-top-positions")).toBeVisible();
  await expect(page.getByText(/XIRR|TWRR/)).toHaveCount(0);
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-report-desktop");
  expect(evidence.reads.every((read) => read.startsWith("GET "))).toBe(true);
  expect(evidence.reads.some((read) => read.includes("/api/performance/"))).toBe(false);
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 report partial source coverage stays beside the historical value", async ({
  page,
}, testInfo) => {
  const evidence = await installReportsApi(page, "report-coverage");
  await page.goto(`/v2/reports/${uiV2CapitalPreviousMonthId}`);
  await expect(page.getByTestId("report-net")).toHaveText("2 761 300 ₽");
  await expect(page.getByTestId("portfolio-coverage-note")).toContainText(
    "Частично: нет снимка счёта: Синтетический старый вклад",
  );
  await assertBounded(page);
  await capture(page, testInfo, "issue-538-report-partial");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 historical report partial: one failed widget never blanks the report", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Failure-state proof once");
  const evidence = await installReportsApi(page, "report-partial");
  await page.goto(`/v2/reports/${uiV2CapitalPreviousMonthId}`);
  await expect(page.getByTestId("report-net")).toContainText("2 761 300 ₽");
  await expect(page.getByText("Данные временно недоступны").first()).toBeVisible();
  await expect(page.getByTestId("report-holding-cash-701")).toBeVisible();
  await expect(page.getByTestId("report-holding-position-501")).toHaveCount(0);
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-report-partial");
  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

test("ui-v2 historical report contextual window: an older report keeps its highlight for 3 and 12", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "1440x900", "Regression evidence captured once");
  const evidence = await installReportsApi(page, "report-older-than-window");
  await page.goto(`/v2/reports/${olderReportId}`);
  const history = page.getByTestId("report-history");

  // 2030-12 is older than the latest twelve CLOSED reports, so the window must end
  // at the opened report instead of sliding to latest-global history.
  await expect(history).toHaveAttribute("data-point-count", "12");
  await expect(history).toHaveAttribute("data-window-last-id", String(olderReportId));
  await expect(history.locator('[data-highlight-key="2030-12"]')).toHaveCount(1);
  const period = page.getByRole("group", { name: "Период истории", exact: true });
  await expect(period.getByRole("button", { name: "12 месяцев" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-report-contextual-window-12");

  await period.getByRole("button", { name: "3 месяца" }).click();
  await expect(period.getByRole("button", { name: "3 месяца" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(period.getByRole("button", { name: "12 месяцев" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  await expect(history).toHaveAttribute("data-point-count", "3");
  await expect(history).toHaveAttribute("data-window-last-id", String(olderReportId));
  await expect(history.locator('[data-highlight-key="2030-12"]')).toHaveCount(1);
  await assertBounded(page);
  await capture(page, testInfo, "ui-v2-report-contextual-window-3");

  expect(evidence.unexpected).toEqual([]);
  expect(evidence.errors).toEqual([]);
});

for (const scene of ["draft", "unknown", "current"] as const) {
  test(`ui-v2 historical report deep link ${scene}: current and historical never blur`, async ({
    page,
  }, testInfo) => {
    test.skip(testInfo.project.name !== "1440x900", "State evidence captured once");
    const evidence = await installReportsApi(page, "report");
    const path =
      scene === "draft"
        ? "/v2/reports/12"
        : scene === "unknown"
          ? "/v2/reports/999"
          : `/v2/reports/${uiV2CapitalMonthId}`;
    await page.goto(path);
    if (scene === "draft") {
      await expect(page.getByRole("heading", { name: "Этот месяц ещё не закрыт" })).toBeVisible();
      await expect(page.getByText(/черновик, не исторический отчёт/)).toBeVisible();
    } else if (scene === "unknown") {
      await expect(page.getByRole("heading", { name: "Отчёт не найден" })).toBeVisible();
    } else {
      await expect(page.getByRole("heading", { name: "Это текущий отчёт" })).toBeVisible();
    }
    await expect(page.getByTestId("report-net")).toHaveCount(0);
    await assertBounded(page);
    await capture(page, testInfo, `ui-v2-report-deep-link-${scene}`);
    expect(evidence.unexpected).toEqual([]);
    expect(evidence.errors).toEqual([]);
  });
}

test("ui-v2 salary tax in month and closed report fits desktop and mobile @viewport-owned", async ({
  page,
}, testInfo) => {
  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(viewport);
    for (const report of [false, true]) {
      await page.unrouteAll({ behavior: "wait" });
      if (report) await installReportsApi(page, "report");
      else await installCloseApi(page);
      const monthId = report ? uiV2CapitalPreviousMonthId : 12;
      const fixture = payrollFixture(monthId);
      fixture.net.amount = "87500.00";
      fixture.withheld.amount = "12500.00";
      await page.route(`**/api/incomes/payroll/${monthId}`, (route) =>
        route.fulfill({ json: fixture }),
      );
      await page.goto(report ? `/v2/reports/${monthId}` : `/v2/close?month=${monthId}`);
      const block = page.getByRole("region", { name: "Налог на зарплату" });
      await expect(block).toBeVisible();
      await expect(block).toContainText("До налога 100 000 ₽");
      await expect(block).toContainText("Удержано по записи 12 500 ₽");
      await expect(block).toContainText("Расчётный налог (13% + 15%) 14 000,01 ₽");
      await expect(block).toContainText("На руки 87 500 ₽");
      await expect(block.getByText(/Выплата отличается/)).toHaveCount(1);
      const bounded = await block.evaluate((element) => {
        const rect = element.getBoundingClientRect();
        return (
          rect.left >= 0 &&
          rect.right <= innerWidth &&
          element.scrollWidth <= element.clientWidth + 1
        );
      });
      expect(bounded).toBe(true);
      await block.scrollIntoViewIfNeeded();
      await capture(page, testInfo, `t4-salary-${report ? "report" : "month"}-${viewport.width}`);
      await block.screenshot({
        path: path.resolve(
          ".visual-audit",
          testInfo.project.name,
          `t4-salary-block-${report ? "report" : "month"}-${viewport.width}.png`,
        ),
      });
    }
  }
});

test("ui-v2 mobile month rows keep amounts and actions together @viewport-owned", async ({
  page,
}) => {
  await installReportsApi(page);
  await page.goto("/v2/data/months");
  const row = page.getByTestId("reports-row-91");
  const amount = row.getByText("2 803 900 ₽", { exact: true });
  const actions = row.getByRole("button", { name: /Действия месяца/ });
  for (const width of [360, 390]) {
    await page.setViewportSize({ width, height: 812 });
    await expect(amount).toBeVisible();
    await expect(row.getByText("Ликвидный капитал", { exact: true })).toBeVisible();
    const name = row.getByRole("rowheader").locator("span").first();
    for (const value of [name, amount]) {
      expect(
        await value.evaluate((el) => {
          const text = document.createRange();
          text.selectNodeContents(el);
          return text.getClientRects().length;
        }),
      ).toBe(1);
    }
    const open = await row.getByRole("link", { name: "Открыть" }).boundingBox();
    const menu = await actions.boundingBox();
    if (!open || !menu) throw new Error("Month actions are missing");
    expect(menu.x).toBeGreaterThanOrEqual(open.x + open.width);
    expect(menu.x + menu.width).toBeLessThanOrEqual(width);
    await actions.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("menuitem", { name: "Редактор" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(actions).toBeFocused();
    await assertBounded(page);
  }
});

test.describe("ui-v2 shared desktop shell @viewport-owned", () => {
  test.use({ hasTouch: true, reducedMotion: "no-preference" });
  test("keeps selected figures stable, including gaps, edges, keyboard, touch and motion", async ({
    page,
  }, testInfo) => {
    const evidence = await installApi(page);
    await page.goto("/?month=12#v2-main");
    await expect(page.getByTestId("v2-report-context")).toContainText(/Июль.2031 · закрыт/);
    await expect(page.getByTestId("v2-draft-action")).toHaveAccessibleName(
      /Август.2031, 4 из 9 шагов. Продолжить/,
    );
    const menu = page.getByRole("navigation", { name: "Основная навигация" });
    await expect(menu.getByRole("link")).toHaveText([
      "Обзор",
      "Портфель",
      "Доходы",
      "Расходы",
      "Настройки",
    ]);
    const chart = page.getByTestId("v2-capital-history");
    const marks = chart.getByRole("button");
    const tip = chart.getByRole("tooltip");
    const latest = marks.last();
    const first = marks.first();
    await expect(chart.locator(".recharts-surface")).toBeVisible();
    await expect(marks).toHaveCount(6);
    await first.focus();
    await page.keyboard.press("ArrowRight");
    await expect(tip).toHaveText(/Нет данных/);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page).not.toHaveURL(/homePoint=/);
    await page.keyboard.press("Escape");
    await page.keyboard.press("End");
    await expect(latest).toBeFocused();
    await expect(tip).toContainText(/Июль.2031/);
    await expect(tip).toHaveCSS("transition-duration", "0.4s");
    await expect(tip).toHaveCSS("transition-timing-function", "ease");
    const scroll = await page.evaluate(() => window.scrollY);
    await page.keyboard.press("Enter");
    await expect(latest).toBeFocused();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(scroll);
    const open = page.getByRole("button", { name: /Разбор изменения капитала/ });
    await open.click();
    const dialog = page.getByRole("dialog", { name: /Изменение капитала/ });
    await expect(dialog).toContainText(/Июль.2031/);
    await expect(dialog).toHaveCSS("transition-duration", "0.245s");
    await expect(dialog).toHaveCSS("transform", "none");
    await expect(dialog.getByRole("link", { name: /Распределение активов/ })).toHaveAttribute(
      "href",
      "/v2/capital/allocation?month=91",
    );
    await page.keyboard.press("Escape");
    await expect(open).toBeFocused();
    const closed = page.locator("dialog").filter({ hasText: /Изменение капитала/ });
    await expect(closed).toHaveCSS("transition-duration", "0.155s, 0.155s, 0.155s");
    await first.tap();
    await expect(open).toHaveAccessibleName(/Февраль.2031/);
    await open.tap();
    await expect(dialog).toContainText(/Февраль.2031/);
    await dialog.getByRole("button", { name: "Закрыть" }).tap();
    await expect(open).toBeFocused();
    await page.getByRole("button", { name: /Пассивный доход/ }).click();
    const bars = page.getByTestId("v2-passive-history");
    const measures = () =>
      bars
        .locator(".recharts-bar-rectangle path,.recharts-reference-line-line")
        .evaluateAll((nodes) =>
          nodes.map((node) => [node.getAttribute("d"), node.getAttribute("y1")]),
        );
    await expect(bars.locator(".recharts-surface")).toBeVisible();
    const before = await measures();
    const initialReads = evidence.reads.length;
    expect(before.length).toBeGreaterThan(3);
    const buttons = bars.getByRole("button");
    await buttons.first().hover();
    await buttons.last().hover();
    const incomeTip = bars.getByRole("tooltip");
    await expect(incomeTip).toContainText(/Июль.2031/);
    await expect(incomeTip).toHaveCSS("transition-duration", "0.4s");
    await expect(incomeTip).toHaveCSS("animation-duration", "0.145s");
    await expect(buttons.last()).toHaveCSS("transition-duration", "0.145s");
    const mutedBar = bars.locator(".recharts-bar-rectangle path").first();
    await expect(mutedBar).toHaveCSS("opacity", "0.5");
    await expect(mutedBar).not.toHaveCSS("transition-duration", "0s");
    expect(await measures()).toEqual(before);
    expect(evidence.reads).toHaveLength(initialReads);
    await buttons.last().press("Enter");
    const passivePanel = page.getByRole("dialog", { name: "Пассивный доход по месяцам" });
    await expect(passivePanel.getByRole("link")).toHaveAttribute("href", "/v2/income?month=91");
    const period = await passivePanel.getByText(/Июль.2031/).boundingBox();
    const amount = await passivePanel.locator("strong").boundingBox();
    if (!period || !amount) throw Error("Missing passive income context");
    expect(amount.y).toBeGreaterThan(period.y + period.height);
    await page.screenshot({
      path: testInfo.outputPath("passive-panel.png"),
      animations: "disabled",
    });
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Тёмная тема" }).click();
    await page.reload();
    await expect(page.getByRole("button", { name: "Светлая тема" })).toBeVisible();
    await expect(page.locator("html")).toHaveCSS("color-scheme", "dark");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.getByRole("button", { name: /Ликвидный капитал/ }).click();
    await open.click();
    await expect(dialog).toHaveCSS("transition-duration", "0s");
    await page.keyboard.press("Escape");
    for (const width of [1440, 1280, 1024]) {
      await page.setViewportSize({ width, height: 900 });
      await assertBounded(page);
      for (const target of [first, latest]) {
        await target.hover();
        await expect(tip).toHaveCSS("transition-duration", "0s");
        await expect(tip).toHaveCSS("animation-duration", "0s");
        await expect(target).toHaveCSS("transition-duration", "0s");
        const rect = await tip.boundingBox(),
          bounds = await chart.boundingBox();
        if (!rect || !bounds) throw Error("Missing tooltip bounds");
        expect(rect.x).toBeGreaterThanOrEqual(bounds.x - 1);
        expect(rect.x + rect.width).toBeLessThanOrEqual(bounds.x + bounds.width + 1);
      }
      await page.screenshot({ path: testInfo.outputPath(`overview-dark-${width}.png`) });
    }
    await page.getByRole("button", { name: "Светлая тема" }).click();
    await page.setViewportSize({ width: 1440, height: 900 });
    await expect(page.locator("html")).toHaveCSS("color-scheme", "light");
    await page.getByRole("button", { name: /Пассивный доход/ }).click();
    await buttons.first().hover();
    await page.screenshot({ path: testInfo.outputPath("passive-light.png") });
    expect(evidence.errors).toEqual([]);
    expect(evidence.unexpected).toEqual([]);
  });
});

test.describe("ui-v2 shared desktop shell with touch", () => {
  test.use({ hasTouch: true, viewport: { width: 1280, height: 675 } });
  test("menu and brand restart a cached section, Back restores its origin @viewport-owned", async ({
    page,
  }, info) => {
    const home = await installApi(page);
    await page.goto("/v2");
    await expect(page.getByTestId("v2-capital")).toBeVisible();
    const menu = page.getByRole("navigation", { name: "Основная навигация" });
    const capital = await installCapitalApi(page);
    await menu.getByRole("link", { name: "Портфель" }).tap();
    await expect(page.getByTestId("capital-class-stock")).toBeVisible();
    const y = () => page.evaluate(() => window.scrollY);
    await page.evaluate(() => window.scrollTo({ top: 245, behavior: "instant" }));
    await expect.poll(y).toBe(245);
    const cached = await installApi(page);
    await menu.getByRole("link", { name: "Обзор" }).tap();
    await expect(page.getByTestId("v2-capital")).toBeInViewport();
    await expect.poll(y).toBe(0);
    await page.goBack();
    await expect(page.getByTestId("capital-class-stock")).toBeVisible();
    await expect.poll(y).toBe(245);
    await page.getByRole("link", { name: /Finance/ }).click();
    await expect(page.getByTestId("v2-capital")).toBeInViewport();
    await expect.poll(y).toBe(0);
    await page.screenshot({ path: info.outputPath("brand-home.png") });
    expect([
      ...home.errors,
      ...home.unexpected,
      ...capital.unexpected,
      ...cached.unexpected,
    ]).toEqual([]);
  });
});

test("ui-v2 Capital prices partition only a confirmed step @viewport-owned", async ({
  page,
}, testInfo) => {
  const { state, errors, unexpected } = await installCapitalApi(page);
  const june = { month: 6, snapshot_date: "2031-06-30" };
  state.months = state.months.map((m) => (m.id === 90 ? { ...m, ...june } : m));
  if (!state.comparison.previous) throw new Error("missing preceding closed month");
  Object.assign(state.comparison.previous, june);
  const rub = (amount: string) => ({ amount, currency: "RUB" });
  const zero = { amount: rub("0.00"), known_subtotal: rub("0.00"), items: [], reason_codes: [] };
  const flow = {
    basis: "monthly_flow_v1" as const,
    start: rub("2739600.00"),
    end: rub("2803900.00"),
    monthly_flow: rub("81700.00"),
    physical_gold_revaluation: zero,
    investment_market_change: {
      ...zero,
      amount: rub("-18600.00"),
      known_subtotal: rub("-18600.00"),
      items: [1, 2].map((account_id) => ({
        account_id,
        instrument_id: null,
        amount: rub(account_id === 1 ? "-13800.00" : "-4800.00"),
        reason_codes: [],
      })),
    },
    unexplained: rub("1200.00"),
  };
  state.comparison.capital_change = {
    reporting_month_id: 91,
    previous_reporting_month_id: 90,
    period_start: "2031-07-01",
    period_end: "2031-07-31",
    component_basis: "known_subtotals",
    reason_codes: [],
    breakdown: null,
    flow_breakdown: flow,
  };
  await page.goto("/v2/capital?month=91#capital-change-title");
  const chart = page.locator("ol").filter({ hasText: "Начало месяца" });
  await expect(chart).toContainText("Акции");
  await expect(chart).toContainText("Облигации");
  await expect(chart).not.toContainText("Брокерские и ИИС без выплат");
  await assertBounded(page);
  await capture(page, testInfo, "capital-confirmed-classes");
  // A one-kopeck mismatch on each account must not cancel across accounts.
  flow.investment_market_change.items[0].amount = rub("-13800.01");
  flow.investment_market_change.items[1].amount = rub("-4799.99");
  await page.reload();
  const prices = page.getByRole("complementary", { name: "Изменение цены по бумагам" });
  await expect(prices).toContainText("Акции");
  await expect(prices).toContainText("Облигации");
  await expect(chart).toContainText("Брокерские и ИИС без выплат");
  await expect(chart).not.toContainText("Акции");
  await assertBounded(page);
  await capture(page, testInfo, "capital-separate-classes");
  expect([...errors, ...unexpected]).toEqual([]);
});

test("ui-v2 shared desktop shell preserves capital filters and scrolls to change and back @viewport-owned", async ({
  page,
}, testInfo) => {
  const evidence = await installCapitalApi(page);
  const selected =
    "/v2/capital?month=91&holding_kind=account&holding_value=account%3A3&holding_label=Test";
  await page.goto(selected);
  const tabs = page.getByRole("navigation", { name: "Разделы портфеля" });
  const change = tabs.getByRole("link", { name: "Изменение" });
  await expect(page.getByTestId("capital-net")).toBeVisible();
  await change.click();
  await expect(page).toHaveURL(`${selected}#capital-change-title`);
  await expect(page.locator("#capital-change-title")).toBeInViewport();
  await expect(tabs).toBeInViewport();
  await expect(page.getByRole("group", { name: "Период изменения" })).toBeInViewport();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  await page.reload();
  await expect(page.locator("#capital-change-title")).toBeInViewport();
  await tabs.getByRole("link", { name: "Состав" }).click();
  await expect(page).toHaveURL(selected);
  await expect(page.getByTestId("capital-net")).toBeInViewport();
  await page.screenshot({ path: testInfo.outputPath("portfolio-light.png") });
  const chart = page.getByTestId("capital-composition");
  await chart.getByRole("button").last().focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("Капитал нетто");
  await page.keyboard.press("Escape");
  await expect(chart.getByRole("button").last()).toBeFocused();
  await page.goBack();
  await expect(page.locator("#capital-change-title")).toBeInViewport();
  await tabs.getByRole("link", { name: "Доходность" }).click();
  await expect(page).toHaveURL(/\/v2\/returns\?view=results&month=91/);
  await expect(tabs.getByRole("link", { name: "Доходность" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await change.press("Enter");
  await expect(page.locator("#capital-change-title")).toBeInViewport();
  await expect(change).toBeFocused();
  await expect(tabs).toBeInViewport();
  await expect(page.getByRole("group", { name: "Период изменения" })).toBeInViewport();
  await page.goto(`${selected}#capital-change-title`);
  await expect(page.locator("#capital-change-title")).toBeFocused();
  await expect(page.locator("#capital-change-title")).toBeInViewport();
  expect(evidence.errors).toEqual([]);
  expect(evidence.unexpected).toEqual([]);
});

test("ui-v2 shared desktop shell retries change after a failed initial comparison @viewport-owned", async ({
  page,
}) => {
  const evidence = await installCapitalApi(page);
  await page.route(
    "**/api/analytics/closed-report-comparison*",
    (route) => route.fulfill({ status: 503, json: {} }),
    { times: 1 },
  );
  await page.goto("/v2/capital#capital-change-title");
  const target = page.locator("#capital-change-title");
  await expect(target).toContainText("Не удалось загрузить изменение капитала");
  await expect(target).toBeInViewport();
  const retry = target.getByRole("button", { name: "Повторить" });
  evidence.state.comparison.capital_change = {
    reporting_month_id: 999,
    previous_reporting_month_id: uiV2CapitalPreviousMonthId,
    period_start: "2031-06-01",
    period_end: "2031-07-31",
    component_basis: "known_subtotals",
    breakdown: null,
    reason_codes: [],
  };
  await retry.click();
  await expect(target).toContainText("Нет данных для сравнения месяцев");
  await expect(target).toBeInViewport();
  evidence.state.comparison.capital_change.reporting_month_id = uiV2CapitalMonthId;
  await retry.click();
  await expect(target).toHaveRole("heading");
  await expect(target).toBeInViewport();
  expect(evidence.errors).toEqual([]);
  expect(evidence.unexpected).toEqual([]);
});
