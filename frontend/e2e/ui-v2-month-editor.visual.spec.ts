import fs from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import type { MonthCloseWorkflow } from "../src/api/monthCloseWorkflow";
import { payrollFixture } from "../src/test/monthSalaryTaxFixtures";
import { event, ISIN, source } from "../src/test/sourceInstrumentFixtures";
import { makeUiV2Checklist, makeUiV2Workflow } from "../src/test/uiV2Fixtures";

const closed = {
  id: 7,
  year: 2030,
  month: 4,
  status: "closed",
  snapshot_date: "2030-04-30",
  source: "manual",
};

test("backend month remarks, securities result and dated position result fit desktop @viewport-owned", async ({
  page,
}, info) => {
  test.setTimeout(120_000);
  const workflow = makeUiV2Workflow();
  workflow.checklist = makeUiV2Checklist({ closed: true });
  workflow.checklist.remark_count = 3;
  workflow.checklist.remarks = Array.from({ length: 3 }, (_, index) => ({
    severity: "warning" as const,
    code: `synthetic_close_remark_${index + 1}`,
    message: `Синтетическое замечание ${index + 1}.`,
    context: {},
  }));
  const positions = workflow.checklist.steps.find((step) => step.id === "positions");
  if (!positions) throw new Error("Missing fixture");
  positions.remark_count = 3;
  workflow.checklist.securities_result = {
    amount: { amount: "12345.67", currency: "RUB" },
    period_start: "2030-03-31",
    as_of: "2030-04-30",
    status: "partial",
    reason_codes: [],
    included_count: 2,
    total_count: 3,
  };
  await installApi(page, { workflow, accounts: [uxAccount] });
  await page.route("**/api/instruments?*", (route) =>
    route.fulfill({ json: [{ ...uxInstrument, isin: ISIN }] }),
  );
  await page.route("**/api/positions?*", (route) =>
    route.fulfill({
      json: [
        {
          id: 31,
          reporting_month_id: 7,
          account_id: 11,
          instrument_id: 21,
          quantity: "123.456789",
          market_value: uxMoney("1661330.85"),
          average_cost_per_unit: null,
          market_price_per_unit: null,
          cost_basis: null,
          unrealized_result: null,
          price_source: "broker_statement_native",
          price_date: "2030-04-30",
          all_time_result: {
            amount: uxMoney("137174.07"),
            as_of: "2030-04-30",
            period_start: "2029-01-01",
            status: "provisional",
            reason_codes: [],
          },
        },
      ],
    }),
  );
  workflow.checklist.has_statement_positions = true;
  const securitiesResult = workflow.checklist.securities_result;
  delete workflow.checklist.securities_result;
  await page.route("**/api/months/7/securities-result", (route) =>
    route.fulfill({ json: securitiesResult }),
  );
  await page.route("**/api/positions/all-time-results?*", (route) =>
    route.fulfill({
      json: {
        "31": {
          amount: uxMoney("137174.07"),
          as_of: "2030-04-30",
          period_start: "2029-01-01",
          status: "provisional",
          reason_codes: [],
        },
      },
    }),
  );
  for (const width of [1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 1000 });
    for (const zoom of [1, 1.25]) {
      await page.goto("/v2/close?month=7");
      await page.evaluate((scale) => {
        document.documentElement.style.zoom = String(scale);
      }, zoom);
      await expect(page.getByText("Закрыт с замечаниями: 3")).toBeVisible();
      await expect(page.getByText("Результат бумаг за месяц")).toBeVisible();
      await expect(page.getByText("известная часть", { exact: true })).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
      ).toBe(true);
      if (width === 1440 && zoom === 1)
        await page.screenshot({
          path: info.outputPath("backend-month-overview.png"),
          fullPage: true,
        });
      await page.goto("/v2/close?month=7&panel=positions");
      await page.evaluate((scale) => {
        document.documentElement.style.zoom = String(scale);
      }, zoom);
      const area = page.locator("#month-work-area");
      await area.evaluate((node) => {
        node.style.width = "720px";
        node.style.maxWidth = "100%";
      });
      await expect(
        area.getByRole("columnheader", { name: "Результат за всё время, ₽" }),
      ).toBeVisible();
      await expect(area.getByRole("link", { name: /137/ })).toHaveAttribute(
        "href",
        /returns\/instrument\//,
      );
      expect(
        await area.getByRole("table").evaluate((node) => node.scrollWidth <= node.clientWidth + 1),
      ).toBe(true);
      if (width === 1440 && zoom === 1)
        await page.screenshot({
          path: info.outputPath("backend-month-positions.png"),
          fullPage: true,
        });
    }
  }
});

test("incomplete month draft keeps honest KPIs, next steps and panel findings at desktop zoom @viewport-owned", async ({
  page,
}, info) => {
  test.setTimeout(120_000);
  const workflow = makeUiV2Workflow();
  workflow.checklist = makeUiV2Checklist();
  const brokers = workflow.checklist.steps.find((step) => step.id === "brokers");
  if (!brokers || !workflow.final_review.available) throw new Error("Fixture missing");
  brokers.state = "empty";
  brokers.has_saved_facts = false;
  brokers.figure = null;
  workflow.checklist.completed_count = 4;
  const general = workflow.checklist.steps.find((step) => step.id === "general");
  if (general?.figure) general.figure.day = closed.snapshot_date;
  workflow.final_review.close_readiness.items = [
    {
      code: "active_account_snapshot_missing",
      severity: "warning",
      message: "Синтетический остаток не сохранён.",
      context: {},
    },
  ];
  await installApi(page, { month: { ...closed, status: "draft" }, workflow });
  for (const width of [1024, 1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 1000 });
    for (const zoom of [1, 1.25]) {
      for (const panel of ["", "close", "liabilities", "positions"]) {
        await page.goto(`/v2/close?month=7${panel ? `&panel=${panel}` : ""}`);
        await page.evaluate((scale) => {
          document.documentElement.style.zoom = String(scale);
        }, zoom);
        if (panel === "liabilities") {
          await expect(page.getByText("Покрытие появится после загрузки выписок")).toBeVisible();
          await expect(page.getByText("Покрытие ипотеки (ориентир):")).toHaveCount(0);
          await expect(page.getByText("Недостаток покрытия:")).toHaveCount(0);
          await expect(page.getByText("Покрытие обязательных расходов:")).toHaveCount(0);
        } else if (panel === "positions") {
          await expect(page.getByText("Синтетический остаток не сохранён.")).toBeVisible();
        } else {
          const kpis = page.getByLabel(panel ? "Итоги месяца" : "Итог месяца", { exact: true });
          await expect(kpis).toContainText("неполный · без брокерских счетов");
          await expect(kpis).not.toContainText(/за месяц|к прошлому месяцу|%/);
          for (const label of ["Пассивный доход", "Покрытие расходов"]) {
            const tile = kpis
              .locator("div")
              .filter({ has: page.getByText(label, { exact: true }) });
            await expect(tile.locator("dd").first()).toHaveText("—");
          }
          await expect(page.getByRole("progressbar")).toHaveAttribute(
            "value",
            String(workflow.checklist.completed_count),
          );
          if (!panel) {
            const filter = page.getByRole("button", { name: "Только незавершённые · 4" });
            const sections = page.getByRole("navigation", { name: "Разделы месяца" });
            await filter.click();
            await expect(sections.getByRole("link")).toHaveCount(5);
            await expect(sections.getByRole("link", { name: /Брокерские выписки/ })).toBeVisible();
            await filter.click();
            await expect(sections.getByRole("link")).toHaveCount(10);
          }
        }
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
        ).toBe(true);
        if (width === 1280 && zoom === 1.25)
          await page.screenshot({
            path: info.outputPath(`draft-${panel || "overview"}-${width}-${zoom}.png`),
            fullPage: true,
          });
      }
    }
  }
  brokers.state = "done";
  brokers.has_saved_facts = true;
  brokers.figure = { kind: "count", amount: null, day: null, count: 2 };
  workflow.checklist.completed_count = 5;
  await page.goto("/v2/close?month=7");
  const kpis = page.getByLabel("Итог месяца", { exact: true });
  await expect(kpis).not.toContainText("неполный · без брокерских счетов");
  await expect(kpis).toContainText("к прошлому месяцу");
});

test("ui-v2 final review keeps broker blockers, evidence and keyboard details @viewport-owned", async ({
  page,
}, testInfo) => {
  const writes: string[] = [];
  page.on("request", (request) => {
    const pathname = new URL(request.url()).pathname;
    if (pathname.startsWith("/api/") && request.method() !== "GET") {
      writes.push(`${request.method()} ${pathname}`);
    }
  });
  await installApi(page);
  const workflow = makeUiV2Workflow({ blocked: true });
  const month = { ...workflow.month, ...closed, status: "draft" as const };
  workflow.month = month;
  const reasons = [
    ["4_Transfers_unsupported", "Переводы требуют сверки"],
    ["5_UFSR_unsupported", "Данные UFSR не поддерживаются"],
    ["commission_basis_unresolved", "Учёт комиссии не подтверждён"],
    ["money_semantics_unsupported", "Денежные операции не разобраны"],
    ["settlement_principal_unresolved", "Основная сумма расчётов не подтверждена"],
    ["unparsed_source_rows", "Есть неразобранные строки отчёта"],
    ["money_semantics_unsupported", "Денежные операции не разобраны"],
    ["new_source_reason", "Нужно исправить перед закрытием"],
    ["constructor", "Нужно исправить перед закрытием"],
  ];
  const items = reasons.map(([code, title], index) => ({
    severity: "hard_blocker" as const,
    code,
    message: `${title}. MyBroker счёт #${index + 1}: исходные доказательства требуют сверки.`,
    context: { count: index + 1, coverage_state: "unknown", bookkeeping_ready: false },
  }));
  workflow.readiness = {
    can_close: false,
    hard_blocker_count: items.length,
    warning_count: 0,
    reason_codes: items.map((item) => item.code),
  };
  if (!workflow.final_review.available) throw new Error("Synthetic final review is missing");
  workflow.final_review.month_header = month;
  workflow.final_review.close_readiness = { can_close: false, items };
  await page.route("**/api/months", (route) => route.fulfill({ json: [month] }));
  await page.route("**/api/months/7", (route) => route.fulfill({ json: month }));
  await page.route("**/api/months/7/close-workflow*", (route) => route.fulfill({ json: workflow }));
  await page.route("**/api/broker-months?reporting_month_id=7", (route) =>
    route.fulfill({ json: [] }),
  );

  for (const width of [1440, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/v2/close?month=7");
    await page
      .getByRole("navigation", { name: "Разделы месяца" })
      .getByRole("link", { name: /Закрыть месяц/ })
      .click();
    await page.getByText("Подробнее о проверках", { exact: true }).click();
    await expect(page).toHaveURL(/\/v2\/close\?.*panel=close/);
    await expect(
      page.getByRole("region", { name: "Рабочая область: Закрыть месяц" }),
    ).toContainText("Готовность, свежесть и источники");
    await expect(
      page.getByText("Предупреждений", { exact: true }).locator("..").locator("strong"),
    ).toHaveText("0");
    await expect(page.getByRole("button", { name: "Закрыть месяц", exact: true })).toBeDisabled();
    const summary = page.getByText("Показать причины и диагностику", { exact: true });
    const details = summary.locator("..");
    await summary.focus();
    await expect(summary).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(details).toHaveAttribute("open", "");
    const rows = details.locator(".final-review__diagnostic-list").first().getByRole("listitem");
    await expect(rows).toHaveCount(items.length);
    for (const [index, item] of items.entries()) {
      const row = rows.nth(index);
      await expect(row.getByText("Блокер", { exact: true })).toBeVisible();
      await expect(row.locator("span").last()).toHaveText(item.message);
      await expect(row.locator("code")).toHaveText(item.code);
      await row.scrollIntoViewIfNeeded();
      await expect(row).toBeVisible();
    }
    await summary.focus();
    await page.keyboard.press("Space");
    await expect(details).not.toHaveAttribute("open");
    await page.keyboard.press("Enter");
    await expect(details).toHaveAttribute("open", "");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
      true,
    );
    await page.screenshot({
      path: testInfo.outputPath(`broker-source-warnings-${width}.png`),
      fullPage: true,
    });
  }
  expect(writes).toEqual([]);
});

for (const outcome of ["success", "expired", "ambiguous"] as const) {
  test(`ui-v2 current-day quote preview ${outcome} is explicit and never blindly retried`, async ({
    page,
  }, testInfo) => {
    const calls = await installApi(page);
    const money = (amount: string) => ({ amount, currency: "RUB" });
    const position = {
      id: 31,
      reporting_month_id: 7,
      account_id: 11,
      instrument_id: 21,
      quantity: "1.000000",
      average_cost_per_unit: money("100.00"),
      market_price_per_unit: money("100.00"),
      market_value: money("100.00"),
      cost_basis: money("100.00"),
      unrealized_result: money("0.00"),
      accrued_interest: money("15.00"),
      price_source: "manual",
      price_date: "2030-04-30",
      updated_at: "2030-04-30T12:00:00Z",
      notes: null,
    };
    let saved = position;
    let previewCalls = 0;
    let applyCalls = 0;
    await page.route("**/api/months/7", (route) =>
      route.fulfill({ json: { ...closed, status: "draft" } }),
    );
    await page.route("**/api/accounts", (route) =>
      route.fulfill({
        json: [
          {
            id: 11,
            name: "Synthetic Broker",
            account_type: "brokerage",
            status: "active",
            include_in_capital: true,
            include_in_returns: true,
          },
        ],
      }),
    );
    await page.route("**/api/instruments?active=true", (route) =>
      route.fulfill({
        json: [
          {
            id: 21,
            name: "Synthetic Stock",
            ticker: "SYN",
            instrument_type: "stock",
            currency: "RUB",
            is_active: true,
            manual_price_allowed: true,
          },
        ],
      }),
    );
    await page.route("**/api/positions?month_id=7", (route) => route.fulfill({ json: [saved] }));
    await page.route("**/api/months/7/quote-preview", async (route) => {
      previewCalls++;
      await route.fulfill({
        json: {
          reporting_month_id: 7,
          month_status: "draft",
          target_date: "2030-04-30",
          month_editable: true,
          batch_error: null,
          batch_error_reason: null,
          preview_id: "synthetic-preview",
          rows: [
            {
              position_snapshot_id: 31,
              account_id: 11,
              instrument_id: 21,
              instrument_name: "Synthetic Stock",
              instrument_type: "stock",
              mapping_state: "mapped",
              identity: {
                provider: "t_invest",
                provider_instrument_id: "synthetic",
                provider_venue_id: null,
              },
              current_market_price_per_unit: money("100.00"),
              current_price_date: "2030-04-30",
              current_price_source: "manual",
              proposed_market_price_per_unit: money("110.00"),
              proposed_price_date: "2030-04-30",
              proposed_quote_kind: "last",
              proposed_raw_price: "110.00",
              proposed_raw_price_basis: "R",
              fetched_at_utc: "2030-04-30T12:00:00Z",
              freshness_status: "ok",
              status: "ok",
              failure_reason: null,
              message: null,
              apply_allowed: true,
            },
          ],
        },
      });
    });
    await page.route("**/api/months/7/quote-apply", async (route) => {
      applyCalls++;
      expect(route.request().postDataJSON()).toMatchObject({
        preview_id: "synthetic-preview",
        rows: [
          {
            position_snapshot_id: 31,
            expected_market_price_per_unit: money("110.00"),
            expected_quote_kind: "last",
          },
        ],
      });
      if (outcome === "expired") {
        await route.fulfill({
          status: 409,
          json: { error: { code: "preview_evidence_invalid", message: "synthetic", details: [] } },
        });
        return;
      }
      saved = {
        ...position,
        market_price_per_unit: money("110.00"),
        market_value: money("125.00"),
        price_source: "t_invest",
      };
      if (outcome === "ambiguous") {
        await route.abort("failed");
        return;
      }
      await route.fulfill({
        json: {
          reporting_month_id: 7,
          applied_count: 1,
          rows: [
            {
              position_snapshot_id: 31,
              market_price_per_unit: saved.market_price_per_unit,
              price_source: saved.price_source,
              price_date: saved.price_date,
              accrued_interest: saved.accrued_interest,
              market_value: saved.market_value,
              unrealized_result: money("25.00"),
              freshness: "ok",
            },
          ],
        },
      });
    });
    await page.goto("/v2/data/months/7?section=positions#month-quotes");
    await expect(page.getByRole("heading", { name: "Счета и позиции", exact: true })).toBeVisible();
    expect(previewCalls).toBe(0);
    expect(applyCalls).toBe(0);
    expect(calls.every((call) => call.startsWith("GET "))).toBe(true);
    await page.getByRole("button", { name: "Обновить котировки" }).click();
    await page.getByRole("button", { name: "Применить выбранные" }).click();
    if (outcome === "success") {
      await expect(page.getByText(/Котировки применены: 1/)).toBeVisible();
    } else {
      await expect(
        page.getByText(
          outcome === "expired"
            ? /Предпросмотр больше недействителен/
            : /Результат применения не подтверждён/,
        ),
      ).toBeVisible();
      await expect(page.getByText(/Котировки применены: 1/)).toHaveCount(0);
    }
    await expect(page.getByRole("button", { name: "Применить выбранные" })).toHaveCount(0);
    expect(applyCalls).toBe(1);
    expect(previewCalls).toBe(1);
    const screenshotDir = path.resolve(".visual-audit", testInfo.project.name);
    fs.mkdirSync(screenshotDir, { recursive: true });
    await page.screenshot({
      path: path.join(screenshotDir, `ui-v2-quote-${outcome}.png`),
      fullPage: true,
    });
    await page.reload();
    await expect(page.getByRole("button", { name: "Обновить котировки" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Применить выбранные" })).toHaveCount(0);
    expect(previewCalls).toBe(1);
    expect(applyCalls).toBe(1);
  });
}

async function installApi(
  page: Page,
  overrides: {
    debts?: object[];
    accounts?: object[];
    properties?: object[];
    month?: typeof closed;
    workflow?: MonthCloseWorkflow;
  } = {},
) {
  let month = { ...(overrides.month ?? closed) };
  const calls: string[] = [];
  const expenses: object[] = [];
  const money = { amount: "0.00", currency: "RUB" };
  await page.route("**/api/**", async (route) => {
    if (new URL(route.request().url()).pathname === "/api/positions/all-time-results") {
      await route.fulfill({ json: {} });
      return;
    }
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) {
      await route.continue();
      return;
    }
    calls.push(`${request.method()} ${path}`);
    if (path === "/api/months" && request.method() === "GET") {
      await route.fulfill({ json: [month] });
    } else if (path === "/api/months/7/close-workflow") {
      const workflow = overrides.workflow ?? makeUiV2Workflow();
      workflow.month = { ...workflow.month, ...month, status: month.status as "draft" | "closed" };
      if (workflow.final_review.available) workflow.final_review.month_header = workflow.month;
      await route.fulfill({ json: workflow });
    } else if (path === "/api/months/7" && request.method() === "GET") {
      await route.fulfill({ json: month });
    } else if (path === "/api/months/7" && request.method() === "PATCH") {
      month = { ...month, ...request.postDataJSON() };
      await route.fulfill({ json: month });
    } else if (path === "/api/months/7/reopen" && request.method() === "POST") {
      month = { ...month, status: "draft" };
      await route.fulfill({ json: month });
    } else if (path === "/api/incomes/payroll/7") {
      const data = payrollFixture(7);
      data.gross =
        data.net =
        data.withheld =
          { amount: null, state: "missing", source: "salary_rows" };
      data.payroll_check = "unavailable";
      data.salary_net_basis = "unavailable";
      data.estimated_tax = data.estimated_net = null;
      data.rates_bps = [];
      data.year_basis = "history_gap";
      await route.fulfill({ json: data });
    } else if (path === "/api/months/7/summary") {
      await route.fulfill({
        json: {
          month,
          salary_tax: { tax: money, calculated_net: money },
          salary_actual_net: money,
          coverage: { coverage_pct: null },
        },
      });
    } else if (path === "/api/months/7/dashboard") {
      await route.fulfill({
        json: { month, mortgage: null, summary: { liquid_capital: { linked_pairs: [] } } },
      });
    } else if (path === "/api/cash-balances/total") {
      await route.fulfill({
        json: { reporting_month_id: 7, total: money, total_in_capital: money },
      });
    } else if (path === "/api/expenses") {
      if (request.method() === "POST") {
        const row = { id: expenses.length + 1, is_recurring: false, ...request.postDataJSON() };
        expenses.push(row);
        await route.fulfill({ json: row });
      } else await route.fulfill({ json: expenses });
    } else if (path === "/api/debts" && request.method() === "GET" && overrides.debts) {
      await route.fulfill({ json: overrides.debts });
    } else if (path === "/api/accounts" && request.method() === "GET" && overrides.accounts) {
      await route.fulfill({ json: overrides.accounts });
    } else if (path === "/api/properties" && request.method() === "GET" && overrides.properties) {
      await route.fulfill({ json: overrides.properties });
    } else if (
      [
        "/api/broker-months/intakes",
        "/api/incomes",
        "/api/accounts",
        "/api/instruments",
        "/api/deposits",
        "/api/cash-balances",
        "/api/debts",
        "/api/properties",
        "/api/positions",
        "/api/investment-flows",
        "/api/expected-flows",
        "/api/savings",
        "/api/planned-budget",
        "/api/planned-budget/comparison",
      ].includes(path) &&
      request.method() === "GET"
    ) {
      await route.fulfill({ json: [] });
    } else if (path === "/api/comments" && request.method() === "GET") {
      await route.fulfill({ json: [] });
    } else {
      await route.fulfill({
        status: 404,
        json: { error: { code: "not_found", message: "synthetic", details: [] } },
      });
    }
  });
  return calls;
}

test("browser Back keeps an unsaved month until the user confirms", async ({ page }) => {
  await installApi(page);
  await page.goto("/v2/data/months");
  await page.goto("/v2/data/months/7");
  await expect(page.getByLabel("Дата снимка")).toHaveCount(0);
  await page.getByRole("button", { name: "Действия месяца" }).click();
  await page.getByRole("menuitem", { name: "Открыть месяц заново" }).click();
  await page.getByRole("button", { name: "Открыть заново", exact: true }).click();
  await page.getByLabel("Дата снимка").fill("2030-04-29");
  await page.evaluate(() => window.history.back());
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await page.getByRole("button", { name: "Остаться", exact: true }).click();
  await expect(page.getByLabel("Дата снимка")).toHaveValue("2030-04-29");
  await expect(page).toHaveURL(/\/v2\/close\?month=7&panel=general$/);
  await page.evaluate(() => window.history.back());
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await page.getByRole("button", { name: "Перейти без сохранения", exact: true }).click();
  await expect(page).toHaveURL(/\/v2\/data\/months$/);
});

test("saving removes the history guard and Back returns to the month list", async ({ page }) => {
  await installApi(page);
  await page.goto("/v2/data/months");
  await page.goto("/v2/data/months/7");
  await page.getByRole("button", { name: "Действия месяца" }).click();
  await page.getByRole("menuitem", { name: "Открыть месяц заново" }).click();
  await page.getByRole("button", { name: "Открыть заново", exact: true }).click();
  await page.getByLabel("Дата снимка").fill("2030-04-29");
  await page.getByRole("button", { name: "Сохранить общие данные" }).click();
  await expect(page.getByText("Сохранено", { exact: true })).toBeVisible();
  await expect
    .poll(() => page.evaluate(() => window.history.state?.monthEditorDirtyGuard ?? null))
    .toBeNull();
  await page.evaluate(() => window.history.back());
  await expect(page).toHaveURL(/\/v2\/data\/months$/);
});

for (const width of [1280]) {
  test(
    `native month editor ${width}px and keyboard`,
    { tag: "@viewport-owned" },
    async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 900 });
      const calls = await installApi(page);
      await page.goto("/v2/data/months/7?from=monthly-close-v2&monthId=7&step=month_setup");
      await expect(page.getByRole("heading", { level: 1, name: "Апрель 2030" })).toBeVisible();
      await expect(
        page.getByRole("main").getByText("Апрель 2030", { exact: true }).first(),
      ).toBeVisible();
      await expect(page.getByLabel("Дата снимка")).toHaveCount(0);
      await expect(page.getByRole("link", { name: "← К месяцу" })).toHaveAttribute(
        "href",
        expect.stringContaining("month=7"),
      );
      await page.keyboard.press("Tab");
      expect(await page.evaluate(() => document.activeElement?.tagName)).toBe("A");
      await page.getByRole("button", { name: "Действия месяца" }).click();
      await page.getByRole("menuitem", { name: "Открыть месяц заново" }).click();
      await page.getByRole("button", { name: "Открыть заново", exact: true }).click();
      await expect(page.getByLabel("Дата снимка")).toBeEnabled();
      expect(calls.filter((call) => call === "GET /api/months/7").length).toBeGreaterThanOrEqual(2);
      expect(calls).toContain("POST /api/months/7/reopen");
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
      ).toBe(true);
      await page.screenshot({
        path: testInfo.outputPath(`month-editor-${width}.png`),
        fullPage: true,
      });
    },
  );
}

const leaves = [
  ["income", "Зарплата и другие доходы", "Зарплата и другие доходы"],
  ["assets", "Депозиты, накопления и деньги", "Депозиты, накопления и деньги"],
  ["positions", "Счета и позиции", "Счета и позиции"],
  ["payouts", "Выплаты", "Выплаты"],
  ["budget", "Расходы и план", "Расходы и план"],
  ["liabilities", "Долги, кредитка и недвижимость", "Долги, кредитка и недвижимость"],
] as const;

async function expectAvailableWorkspaceWidth(page: Page, selector: string) {
  const geometry = await page.locator(selector).evaluate((element) => {
    const parent = element.parentElement;
    if (!parent) throw new Error("Workspace parent is missing");
    const parentStyle = getComputedStyle(parent);
    const parentRect = parent.getBoundingClientRect();
    const areaRect = element.getBoundingClientRect();
    const leftPadding = Number.parseFloat(parentStyle.paddingLeft) || 0;
    const rightPadding = Number.parseFloat(parentStyle.paddingRight) || 0;
    const availableWidth = parent.clientWidth - leftPadding - rightPadding;
    const contentLeft = parentRect.left + parent.clientLeft + leftPadding;
    return {
      width: areaRect.width,
      left: areaRect.left,
      right: areaRect.right,
      availableWidth,
      contentLeft,
      contentRight: contentLeft + availableWidth,
    };
  });
  // A 960px cap was valid before the desktop workspace expanded to its
  // available width. Keep the regression guard and assert the parent content fit.
  expect(geometry.width).toBeGreaterThan(960);
  expect(geometry.width).toBeGreaterThanOrEqual(geometry.availableWidth - 1);
  expect(geometry.width).toBeLessThanOrEqual(geometry.availableWidth + 1);
  expect(geometry.left).toBeGreaterThanOrEqual(geometry.contentLeft - 1);
  expect(geometry.right).toBeLessThanOrEqual(geometry.contentRight + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
    true,
  );
}

for (const [id, , heading] of leaves) {
  test(`deep link ${id} uses exact CLOSED month`, async ({ page }, testInfo) => {
    const calls = await installApi(page);
    await page.goto(`/v2/data/months/7?section=${id}`);
    if (id === "assets" || id === "liabilities") {
      await expect(page.getByRole("heading", { name: "Апрель 2030", exact: true })).toBeVisible();
      await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
      await expect(page.getByRole("table")).toHaveCount(0);
    } else await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
    await expect(page.getByRole("main")).toContainText("Апрель 2030");
    if (testInfo.project.name === "1920x1080")
      await expectAvailableWorkspaceWidth(page, "[data-month-editor]");
    // Closed leaves expose no enabled mutation fields; filters remain available.
    const inputs = page.locator(
      'main input:not([type="search"]):not(#payout-exp-version), main textarea',
    );
    for (const input of await inputs.all()) await expect(input).toBeDisabled();
    expect(calls.every((call) => call.startsWith("GET "))).toBe(true);
    expect(calls).toContain("GET /api/months/7");
  });
}

for (const width of [1280]) {
  test(
    `aggregate six leaves write readback navigation ${width}px`,
    { tag: "@viewport-owned" },
    async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 900 });
      const calls = await installApi(page);
      await page.goto(
        "/v2/data/months/7?from=monthly-close-v2&monthId=7&step=month_setup&extra=keep#editor",
      );
      await page.getByRole("button", { name: "Действия месяца" }).click();
      await page.getByRole("menuitem", { name: "Открыть месяц заново" }).click();
      await page.getByRole("button", { name: "Открыть заново", exact: true }).click();
      await expect(page.getByLabel("Дата снимка")).toBeEnabled();
      const tabs = page.getByRole("navigation", { name: "Разделы месяца" });
      for (const [id, label, heading] of leaves) {
        await tabs.getByRole("link", { name: label, exact: true }).focus();
        await page.keyboard.press("Enter");
        await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
        const writeField = {
          income: "Премия",
          assets: "Название вклада",
          positions: "Количество",
          payouts: "Брутто",
          budget: "Категория расхода",
          liabilities: "Название долга",
        }[id];
        if (id === "assets")
          await page.getByRole("button", { name: "+ Добавить вклад", exact: true }).click();
        if (id === "liabilities") await page.getByText("+ Добавить долг", { exact: true }).click();
        await expect(page.getByLabel(writeField, { exact: true })).toBeEnabled();
        const url = new URL(page.url());
        expect(url.pathname).toBe("/v2/close");
        expect(url.searchParams.get("panel")).toBe(id);
        expect(url.searchParams.get("extra")).toBe("keep");
        expect(url.hash).toBe("#editor");
        await expect(page.getByRole("link", { name: "← К месяцу" })).toHaveAttribute(
          "href",
          expect.stringContaining("month=7"),
        );
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
        ).toBe(true);
        await page.screenshot({ path: testInfo.outputPath(`${id}-${width}.png`), fullPage: true });
      }
      await tabs.getByRole("link", { name: "Расходы и план", exact: true }).click();
      await page.getByLabel("Категория расхода", { exact: true }).fill("Синтетический расход");
      await page.getByLabel("Сумма расхода", { exact: true }).fill("123.45");
      await tabs.getByRole("link", { name: "Депозиты, накопления и деньги", exact: true }).click();
      await expect(page.getByRole("alertdialog")).toBeVisible();
      await page.getByRole("button", { name: "Остаться", exact: true }).click();
      await expect(page.getByLabel("Сумма расхода", { exact: true })).toHaveValue("123,45");
      await page.getByRole("button", { name: "Добавить расход", exact: true }).click();
      await expect(page.getByText("Сохранено", { exact: true })).toBeVisible();
      const write = calls.indexOf("POST /api/expenses");
      expect(write).toBeGreaterThan(-1);
      expect(calls.slice(write + 1)).toContain("GET /api/expenses");
      expect(calls.slice(write + 1)).toContain("GET /api/months/7");
      await expect(
        page.getByRole("cell", { name: "Синтетический расход", exact: true }),
      ).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
      ).toBe(true);
      await page.screenshot({
        path: testInfo.outputPath(`budget-readback-${width}.png`),
        fullPage: true,
      });
      await tabs.getByRole("link", { name: "Депозиты, накопления и деньги", exact: true }).click();
      await tabs.getByRole("link", { name: "Расходы и план", exact: true }).click();
      await expect(
        page.getByRole("cell", { name: "Синтетический расход", exact: true }),
      ).toBeVisible();
    },
  );
}

test("invalid and duplicate sections fail closed", async ({ page }) => {
  await installApi(page);
  for (const query of ["section=unknown", "section=income&section=budget", "section=constructor"]) {
    await page.goto(`/v2/data/months/7?${query}`);
    await expect(page.getByText("Неизвестный раздел")).toBeVisible();
    await expect(page.getByRole("heading", { name: "Зарплата и прочее", exact: true })).toHaveCount(
      0,
    );
  }
});

test("dirty leaf guards link, tab, beforeunload and browser Back", async ({ page }) => {
  await installApi(page);
  await page.goto("/v2/data/months");
  await page.goto("/v2/data/months/7");
  await page.getByRole("button", { name: "Действия месяца" }).click();
  await page.getByRole("menuitem", { name: "Открыть месяц заново" }).click();
  await page.getByRole("button", { name: "Открыть заново", exact: true }).click();
  await page
    .getByRole("navigation", { name: "Разделы месяца" })
    .getByRole("link", { name: "Расходы и план", exact: true })
    .click();
  await page.getByLabel("Категория расхода", { exact: true }).fill("Черновик");
  await expect
    .poll(() =>
      page.evaluate(() => {
        const event = new Event("beforeunload", { cancelable: true });
        window.dispatchEvent(event);
        return event.defaultPrevented;
      }),
    )
    .toBe(true);
  await page.getByRole("link", { name: "← К месяцу" }).click();
  await page.getByRole("button", { name: "Остаться", exact: true }).click();
  await page.evaluate(() => window.history.back());
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await page.getByRole("button", { name: "Остаться", exact: true }).click();
  await expect(page.getByLabel("Категория расхода", { exact: true })).toHaveValue("Черновик");
  await expect(page).toHaveURL(/\/v2\/close\?month=7&panel=budget$/);
  await page.evaluate(() => window.history.back());
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await page.getByRole("button", { name: "Перейти без сохранения", exact: true }).click();
  await expect(page).toHaveURL(/\/v2\/close\?month=7&panel=general$/);
  await expect(page.getByLabel("Дата снимка")).toBeVisible();
  await page
    .getByRole("navigation", { name: "Разделы месяца" })
    .getByRole("link", { name: "Расходы и план", exact: true })
    .click();
  await page.getByLabel("Категория расхода", { exact: true }).fill("Отбросить");
  await page
    .getByRole("navigation", { name: "Разделы месяца" })
    .getByRole("link", { name: "Депозиты, накопления и деньги", exact: true })
    .click();
  await page.getByRole("button", { name: "Перейти без сохранения", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Депозиты", exact: true })).toBeVisible();
});

for (const width of [1280]) {
  test(
    `#650 debt stacked editor ${width}px keeps Save/Cancel reachable without horizontal page scroll`,
    { tag: "@viewport-owned" },
    async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 900 });
      const longAccount = `Синтетический очень длинный накопительный счёт ${"· подразделение ".repeat(6)}`;
      // One catch-all mock serves the #650 fixtures: no overlapping routes.
      await installApi(page, {
        debts: [
          {
            id: 1,
            reporting_month_id: 7,
            debt_type: "credit_card",
            name: "Основная карта с очень длинным названием для проверки переноса",
            current_balance: { amount: "1234567890.50", currency: "RUB" },
            include_in_liquid_capital: true,
            linked_account_id: null,
            annual_rate: "19.90",
            next_due_date: "2030-06-20",
            contract_end_date: null,
            notes: null,
          },
        ],
        accounts: [
          {
            id: 11,
            name: longAccount,
            account_type: "deposit",
            status: "active",
            external_code: null,
            include_in_capital: true,
            include_in_returns: true,
            notes: null,
          },
        ],
        properties: [],
      });

      await page.goto("/v2/data/months");
      await page.goto("/v2/data/months/7");
      await page.getByRole("button", { name: "Действия месяца" }).click();
      await page.getByRole("menuitem", { name: "Открыть месяц заново" }).click();
      const reopened = page.waitForResponse(
        async (response) =>
          new URL(response.url()).pathname === "/api/months/7" &&
          response.request().method() === "GET" &&
          response.ok() &&
          (await response.json()).status === "draft",
      );
      await page.getByRole("button", { name: "Открыть заново", exact: true }).click();
      expect((await (await reopened).json()).status).toBe("draft");
      await expect(page.getByRole("button", { name: "Открыть заново", exact: true })).toHaveCount(
        0,
      );
      const debtsRead = page.waitForResponse(
        (response) => new URL(response.url()).pathname === "/api/debts" && response.ok(),
      );
      await page
        .getByRole("navigation", { name: "Разделы месяца" })
        .getByRole("link", { name: "Долги, кредитка и недвижимость", exact: true })
        .click();
      await debtsRead;
      const debtsPanel = page.getByRole("region", { name: "Долги месяца", exact: true });
      await expect(debtsPanel).toBeVisible();
      await expect(debtsPanel.getByRole("heading", { name: "Долги", exact: true })).toBeVisible();

      // Owner language, no technical shorthand; money is one unit.

      await expect(page.getByText("Долг по кредитным картам:", { exact: false })).toBeVisible();
      expect(await page.getByText("CC ", { exact: false }).count()).toBe(0);
      expect(await page.locator(".money").count()).toBeGreaterThan(0);

      // Open the stacked editor below the readonly row.
      await page.getByRole("button", { name: /Действия для долга/ }).click();
      await page.getByRole("menuitem", { name: /Изменить долг/ }).click();
      const editor = page.getByRole("form", { name: /Редактирование долга/ });
      await expect(editor).toBeVisible();
      await expect(editor.getByLabel("Название долга")).toBeVisible();
      await expect(editor.getByLabel("Текущий баланс долга")).toBeVisible();
      await expect(editor.getByRole("button", { name: "Сохранить", exact: true })).toBeVisible();
      await expect(editor.getByRole("button", { name: "Отмена" })).toBeVisible();
      await expect(
        page.getByText("Итоги ниже посчитаны по сохранённым данным", { exact: false }),
      ).toBeVisible();

      // Save/Cancel are reachable with vertical scroll only: no page-level horizontal scrolling.
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
      ).toBe(true);
      for (const label of ["Название долга", "Текущий баланс долга", "Годовая ставка, %"]) {
        await editor.getByLabel(label).scrollIntoViewIfNeeded();
        await expect(editor.getByLabel(label)).toBeVisible();
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
        ).toBe(true);
      }
      await editor.getByRole("button", { name: "Сохранить", exact: true }).scrollIntoViewIfNeeded();
      await expect(editor.getByRole("button", { name: "Сохранить", exact: true })).toBeVisible();
      await editor.getByRole("button", { name: "Отмена" }).scrollIntoViewIfNeeded();
      await expect(editor.getByRole("button", { name: "Отмена" })).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
      ).toBe(true);

      // Keyboard reaches Save/Cancel.
      await editor.getByLabel("Название долга").focus();
      await page.keyboard.press("Tab");
      expect(await page.evaluate(() => document.activeElement?.tagName)).not.toBe("BODY");

      await page.screenshot({
        path: testInfo.outputPath(`debt-stacked-editor-${width}.png`),
        fullPage: true,
      });

      // Link editor keeps the same reachable treatment with a long account name.
      await editor.getByRole("button", { name: "Отмена" }).click();
      await page.getByRole("button", { name: /Действия для долга/ }).click();
      await page.getByRole("menuitem", { name: "Связать счёт" }).click();
      const linkEditor = page.getByRole("form", { name: /Связь долга/ });
      await expect(linkEditor).toBeVisible();
      await linkEditor.scrollIntoViewIfNeeded();
      await expect(linkEditor.getByLabel("Счёт для связи с долгом")).toBeVisible();
      await expect(linkEditor.getByRole("button", { name: "Сохранить связь" })).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
      ).toBe(true);
      await page.screenshot({
        path: testInfo.outputPath(`debt-link-editor-${width}.png`),
        fullPage: true,
      });
    },
  );
}

const uxName =
  "Синтетическая облигация с очень длинным названием эмитента и дополнительными условиями выпуска серии 2030";
const uxMoney = (amount: string) => ({ amount, currency: "RUB" });
const uxAccount = {
  id: 11,
  name: "Синтетический брокерский счёт",
  account_type: "brokerage",
  status: "active",
  include_in_capital: true,
  include_in_returns: true,
};
const uxInstrument = {
  id: 21,
  name: uxName,
  ticker: "SYN",
  isin: ISIN,
  instrument_type: "bond",
  currency: "RUB",
  is_active: true,
  manual_price_allowed: true,
};
const uxActual = {
  id: 41,
  reporting_month_id: 7,
  account_id: 11,
  instrument_id: 21,
  flow_type: "coupon",
  event_date: "2030-05-15",
  gross_amount: null,
  tax_amount: null,
  commission_amount: null,
  net_amount: uxMoney("860.00"),
  currency: "RUB",
  source: "broker_statement_native",
  amount_basis: "broker_statement_net_v1",
  statement_link: null,
};

async function installMonthUx(page: Page, status = "draft") {
  const calls = await installApi(page, {
    month: { ...closed, month: 5, snapshot_date: "2030-05-31", status },
    accounts: [uxAccount],
    properties: [
      {
        id: 2,
        reporting_month_id: 7,
        name: "Синтетическая квартира",
        estimated_value: uxMoney("7000000.00"),
        mortgage_balance: uxMoney("3000000.00"),
        monthly_payment: uxMoney("50000.00"),
        mortgage_annual_rate: null,
      },
    ],
  });
  await page.route("**/api/instruments?*", (route) => route.fulfill({ json: [uxInstrument] }));
  await page.route("**/api/positions?*", (route) =>
    route.fulfill({
      json: [
        {
          id: 31,
          reporting_month_id: 7,
          account_id: 11,
          instrument_id: 21,
          quantity: "123.456789",
          average_cost_per_unit: uxMoney("12345.67"),
          market_price_per_unit: uxMoney("13456.78"),
          market_value: uxMoney("1661330.85"),
          cost_basis: uxMoney("1524156.78"),
          unrealized_result: uxMoney("137174.07"),
          accrued_interest: null,
          price_source: "manual",
          price_date: "2030-05-31",
        },
      ],
    }),
  );
  await page.route("**/api/investment-flows?*", (route) => route.fulfill({ json: [uxActual] }));
  await page.route("**/api/expected-flows?*", (route) =>
    route.fulfill({
      json: [
        {
          id: 51,
          reporting_month_id: 7,
          account_id: 11,
          instrument_id: 21,
          flow_type: "coupon",
          expected_date: "2030-06-15",
          gross_amount: uxMoney("500.00"),
          expected_tax_amount: null,
          expected_net_amount: uxMoney("435.00"),
          currency: "RUB",
          source: "manual",
          forecast_version: "v1",
          is_confirmed: false,
          is_approximate: true,
        },
      ],
    }),
  );
  await page.route("**/api/broker-months*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/source-intakes*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/months/7/draft-payouts", (route) =>
    route.fulfill({
      json: {
        reporting_month_id: 7,
        snapshot_date: "2030-05-31",
        status,
        context_digest: "a".repeat(64),
        view_digest: "c".repeat(64),
        eligible_positions: 0,
        items: [],
      },
    }),
  );
  await page.route("**/api/payouts/calendar?*", (route) => route.fulfill({ json: [] }));
  return calls;
}

async function expectNoTableOverflow(page: Page) {
  const geometry = await page
    .locator("main .table-wrap:visible")
    .evaluateAll((nodes) =>
      nodes.map((node) => ({ width: node.clientWidth, scroll: node.scrollWidth })),
    );
  for (const table of geometry) expect(table.scroll).toBeLessThanOrEqual(table.width + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
    true,
  );
  // Numbers must fit their own cells, not merely a hidden outer container.
  const clipped = await page
    .locator("main td.num")
    .evaluateAll((cells) =>
      cells
        .filter((cell) => cell.scrollWidth > cell.clientWidth + 1)
        .map((cell) => cell.textContent),
    );
  expect(clipped).toEqual([]);
}

test("ui-v2 grouped month positions fit 720px with closed quote tools absent @viewport-owned", async ({
  page,
}, info) => {
  await installMonthUx(page, "closed");
  await page.route("**/api/accounts", (route) =>
    route.fulfill({
      json: [uxAccount, { ...uxAccount, id: 12, name: "Синтетический ИИС", account_type: "iis" }],
    }),
  );
  const base = {
    id: 31,
    reporting_month_id: 7,
    account_id: 11,
    instrument_id: 21,
    quantity: "123.456789",
    average_cost_per_unit: uxMoney("12345.67"),
    market_price_per_unit: uxMoney("13456.78"),
    market_value: uxMoney("1661330.85"),
    cost_basis: uxMoney("1524156.78"),
    unrealized_result: uxMoney("137174.07"),
    accrued_interest: null,
    price_source: "manual",
    price_date: "2030-05-31",
  };
  await page.route("**/api/positions?*", (route) =>
    route.fulfill({
      json: [
        base,
        {
          ...base,
          id: 32,
          account_id: 12,
          average_cost_per_unit: null,
          market_price_per_unit: null,
          cost_basis: null,
          unrealized_result: null,
          price_source: "broker_statement_native",
        },
      ],
    }),
  );
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto("/v2/close?month=7&panel=positions");
  const wideArea = page.locator("#month-work-area");
  await expect(wideArea.getByRole("table").first()).toBeVisible();
  await expectAvailableWorkspaceWidth(page, "#month-work-area");
  const nameGaps = await wideArea.locator("tbody tr").evaluateAll((rows) =>
    rows.flatMap((row) => {
      const name = row.querySelector('[class*="instrumentTitle"]');
      const amount = row.querySelector("td:nth-child(2)");
      if (!name || !amount) return [];
      const range = document.createRange();
      range.selectNodeContents(name);
      return [amount.getBoundingClientRect().left - range.getBoundingClientRect().right];
    }),
  );
  expect(nameGaps.length).toBeGreaterThan(0);
  expect(Math.max(...nameGaps)).toBeLessThanOrEqual(480);
  for (const width of [1280, 1440, 1920]) {
    for (const zoom of [1, 1.25]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.goto("/v2/close?month=7&panel=positions");
      await page.evaluate((scale) => {
        document.documentElement.style.zoom = String(scale);
      }, zoom);
      const area = page.locator("#month-work-area");
      await area.evaluate((node) => {
        node.style.width = "720px";
        node.style.maxWidth = "100%";
      });
      const manual = area.getByRole("table", { name: /Синтетический брокерский/ });
      const statement = area.getByRole("table", { name: /Синтетический ИИС/ });
      await expect(manual.getByRole("columnheader", { name: "Цена покупки, ₽" })).toBeVisible();
      await expect(statement.getByRole("columnheader")).toHaveText([
        "Инструмент",
        "Кол-во",
        "Стоимость, ₽",
        "Доля",
      ]);
      await expect(statement).toContainText("по выписке брокера");
      await expect(manual).toContainText("вручную");
      await expect(statement).not.toContainText("RUB");
      await expect(area.getByRole("button", { name: "Обновить котировки" })).toHaveCount(0);
      await expectNoTableOverflow(page);
      await page.screenshot({
        path: info.outputPath(`positions-groups-720-${width}-${zoom}.png`),
        fullPage: true,
      });
    }
  }
});

test("ui-v2 Month UX positions payouts property desktop 100 and 125 percent @viewport-owned", async ({
  page,
}, testInfo) => {
  test.setTimeout(120000);
  const writes: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/") && request.method() !== "GET")
      writes.push(request.url());
  });
  test.setTimeout(120000);
  await installMonthUx(page);
  for (const width of [1280, 1440, 1920]) {
    for (const zoom of [1, 1.25]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.goto("/v2/close?month=7&panel=positions");
      // CSS zoom exercises layout/reflow at the requested desktop scale; not native browser chrome.
      await page.evaluate((scale) => {
        document.documentElement.style.zoom = String(scale);
      }, zoom);
      await expect(
        page.getByRole("heading", { name: "Счета и позиции", exact: true }),
      ).toBeVisible();
      await expect(
        page.getByRole("columnheader", { name: "Результат, ₽", exact: true }),
      ).toBeVisible();
      await expectNoTableOverflow(page);
      // The full instrument name wraps in its cell; no help chip is needed.
      await expect(page.getByRole("table").getByText(uxName, { exact: true })).toBeVisible();
      await expect(page.getByRole("button", { name: /Полное название/ })).toHaveCount(0);
      await page.screenshot({
        path: testInfo.outputPath(`month-positions-${width}-${zoom}.png`),
        fullPage: true,
      });
      const nav = page.getByRole("navigation", { name: "Разделы месяца" });
      await nav.getByRole("link", { name: /Долги, кредитка и недвижимость/ }).click();
      await page.getByText("+ Добавить объект", { exact: true }).click();
      const payment = page.locator("#prop-pay");
      const rate = page.locator("#prop-rate");
      await expect(payment).toBeVisible();
      await expect(rate).toBeVisible();
      await expect(rate).toHaveAccessibleDescription(/Пустая ставка — неизвестно/);
      // Both fields move during the reveal. Compare their geometry in the same frame.
      const { topGap, paymentRight, rateLeft } = await page.evaluate(() => {
        const payBox = document.querySelector("#prop-pay")?.getBoundingClientRect();
        const rateBox = document.querySelector("#prop-rate")?.getBoundingClientRect();
        if (!payBox || !rateBox) throw new Error("Missing property payment or rate field");
        return {
          topGap: Math.abs(payBox.top - rateBox.top),
          paymentRight: payBox.right,
          rateLeft: rateBox.left,
        };
      });
      expect(topGap).toBeLessThan(2);
      expect(paymentRight).toBeLessThan(rateLeft);
      await page.getByRole("button", { name: /Действия для объекта/ }).click();
      await page.getByRole("menuitem", { name: /Изменить объект/ }).click();
      const editor = page.getByRole("region", { name: "Изменение объекта недвижимости" });
      await expect(editor.getByLabel("Ежемесячный платёж")).toBeVisible();
      await expectNoTableOverflow(page);
      await page.screenshot({
        path: testInfo.outputPath(`month-property-${width}-${zoom}.png`),
        fullPage: true,
      });
      await page.getByRole("button", { name: "Отмена", exact: true }).click();
      await nav.getByRole("link", { name: /^Выплаты/ }).click();
      await expect(page.getByRole("heading", { name: "Фактические выплаты" })).toBeVisible();
      await expect(
        page.getByRole("columnheader", { name: "Получено, ₽", exact: true }),
      ).toBeVisible();
      await expect(page.locator("#payout-act-gross")).not.toBeVisible();
      await expectNoTableOverflow(page);
      await page.screenshot({
        path: testInfo.outputPath(`month-payouts-${width}-${zoom}.png`),
        fullPage: true,
      });
    }
  }
  expect(writes).toEqual([]);
});

test("ui-v2 Month payout entry source actual forecast historical date Back Reload and dirty guards @viewport-owned", async ({
  page,
}, testInfo) => {
  const writes: string[] = [];
  const previewBodies: object[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname.startsWith("/api/") && request.method() !== "GET") writes.push(url.pathname);
  });
  await installMonthUx(page);
  const sourceRows = ["SYNTH-01", "SYNTH-02"].map((account, i) => ({
    id: i + 1,
    head_seq: 2,
    manifest_digest: "a".repeat(64),
    covered_from: "2030-05-01",
    covered_to: "2030-05-31",
    contract_version: "source_intake_v1",
    generation: 1,
    document_sha256: "a".repeat(64),
    original_required: true,
    financial_authority: "none",
    finance_link: null,
    history: [],
    proposals: [],
    state: {
      reporting_month_id: null,
      account_id: null,
      default_enabled: true,
      account_currency: null,
      policy_revision: 1,
      overrides: {},
      instrument_decisions: [],
      deferred_isins: [],
    },
    document: {
      provider: "mybroker",
      parser: "mybroker-s1-v2",
      document_sha256: "a".repeat(64),
      filename_account: account,
      source_accounts: [`${account}-000`],
      covered_from: "2030-05-01",
      covered_to: "2030-05-31",
      positions: [],
      trades: [],
      money: [],
      rub_money: [],
      section_inventory: {},
    },
    observations: [],
    exceptions: [],
  }));
  await page.route("**/api/broker-months/intakes*", (route) => route.fulfill({ json: sourceRows }));
  await page.route("**/api/source-returns/instruments?*", (route) => {
    const account = new URL(route.request().url()).searchParams.get("source_account") ?? "";
    const data = source(account);
    data.instruments[0].source_name = uxName;
    data.instruments[0].analysis.events = [
      event({ net_payout_kopecks: 86000, native_source_account: `${account}-000` }),
    ];
    return route.fulfill({ json: data });
  });
  await page.route("**/api/source-returns/quantity-bases?*", (route) => {
    const q = new URL(route.request().url()).searchParams;
    const account = q.get("source_account");
    return route.fulfill({
      json: {
        source_account: account,
        native_source_account: `${account}-000`,
        isin: ISIN,
        on_or_before: "2030-05-31",
        authority: "provisional",
        financial_authority: "none",
        bases: [
          {
            as_of: "2030-04-30",
            quantity: "2.5",
            reason_codes: [],
            quantity_references: ["position:1:0:closing"],
          },
        ],
      },
    });
  });
  await page.route("**/api/source-returns/payout-preview", async (route) => {
    const body = route.request().postDataJSON();
    previewBodies.push(body);
    await route.fulfill({
      json: {
        source_account: body.source_account,
        native_source_account: `${body.source_account}-000`,
        isin: ISIN,
        as_of: body.as_of,
        authority: "provisional",
        financial_authority: "none",
        account_id: null,
        instrument_id: 21,
        quantity: "2.5",
        quantity_authority: "source_observed",
        assumptions: ["fixed_source_quantity_not_entitlement"],
        quantity_references: ["position:1:0:closing"],
        source_references: source().instruments[0].analysis.source_references,
        dependency_fingerprint: "synthetic",
        reason_codes: [],
        provider: "t_invest",
        instrument_uid: "synthetic",
        actuals: [event({ net_payout_kopecks: 86000 })],
        reconciliation_reasons: [],
        failures: [],
        rows: [
          {
            identity_key: "future-1",
            event_kind: "coupon",
            payment_date: "2030-07-01",
            provider_status: "ok",
            source_method: "GetBondCoupons",
            per_unit_amount: "1.23",
            currency: "RUB",
            announced_amount_kopecks: "308",
            personal_tax_known: false,
            status: "future",
            countable_future: true,
            actual_event_keys: [],
            reason_codes: [],
          },
        ],
      },
    });
  });
  await page.goto(`/v2/close?month=7&source_account=SYNTH-01&instrument_isin=${ISIN}`);
  const nav = page.getByRole("navigation", { name: "Разделы месяца" });
  await expect(nav).toBeVisible();
  const order = await nav
    .getByRole("link")
    .evaluateAll((links) =>
      links.map((link) => new URL((link as HTMLAnchorElement).href).searchParams.get("panel")),
    );
  expect(order.indexOf("brokers")).toBeLessThan(order.indexOf("positions"));
  await nav.getByRole("link", { name: /Брокерские выписки/ }).click();
  const technicalDetails = page.getByTestId("broker-sources-technical-details");
  const technicalDetailsSummary = technicalDetails.locator(":scope > summary");
  await expect(technicalDetails).not.toHaveAttribute("open");
  await expect(technicalDetailsSummary).toBeVisible();
  await technicalDetailsSummary.click();
  await expect(technicalDetails).toHaveAttribute("open", "");
  await page.getByText("Наблюдения выплат источника", { exact: true }).click();
  await expect(page.getByRole("region", { name: "Наблюдения выплат источника" })).toContainText(
    "Налог: неизвестен",
  );
  const dates = page.getByLabel("Сохранённая дата количества");
  await dates.selectOption("2030-04-30");
  await expect(page).toHaveURL(/payout_as_of=2030-04-30/);
  await expect(page.getByText(/не заменяет остаток на конец месяца 2030-05-31/)).toBeVisible();
  expect(previewBodies).toEqual([]);
  await expect(
    page.getByRole("button", { name: "Запросить предварительные выплаты Т-Инвест" }),
  ).toHaveCount(0);
  expect(previewBodies).toEqual([]);
  await page.screenshot({
    path: testInfo.outputPath("month-payout-source-actual-future.png"),
    fullPage: true,
  });
  await page.reload();
  await expect(technicalDetails).not.toHaveAttribute("open");
  await expect(technicalDetailsSummary).toBeVisible();
  await technicalDetailsSummary.click();
  await expect(dates).toBeVisible();
  await expect(dates).toHaveValue("2030-04-30");
  await expect(page.getByRole("region", { name: "Будущие кандидаты (future)" })).toHaveCount(0);
  expect(previewBodies).toHaveLength(0);
  await nav.getByRole("link", { name: /Брокерские выписки/ }).click();
  if (!(await technicalDetails.evaluate((element) => (element as HTMLDetailsElement).open)))
    await technicalDetailsSummary.click();
  const durableReview = page.getByRole("region", {
    name: "Долговечный разбор источника",
    exact: true,
  });
  await expect(durableReview).toBeVisible();
  await page.getByLabel("Сохранённый разбор").selectOption("1");
  await page.getByLabel("Валюта предложения счёта").fill("RUB");
  await nav.getByRole("link", { name: /^Выплаты/ }).click();
  await page.getByRole("button", { name: "Остаться", exact: true }).click();
  await expect(page.getByLabel("Валюта предложения счёта")).toHaveValue("RUB");
  await nav.getByRole("link", { name: /^Выплаты/ }).click();
  await page.getByRole("button", { name: "Перейти без сохранения" }).click();
  await expect(page).toHaveURL(/panel=payouts/);
  await page.goBack();
  await expect(page).toHaveURL(/panel=brokers/);
  if (!(await technicalDetails.evaluate((element) => (element as HTMLDetailsElement).open)))
    await technicalDetailsSummary.click();
  await expect(durableReview).toBeVisible();
  await expect(page.getByLabel("Валюта предложения счёта")).toHaveValue("");
  await nav.getByRole("link", { name: /^Выплаты/ }).click();
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  await expect(page.locator("#month-panel-total")).toContainText("860");
  await expect(page.locator("#month-panel-total")).not.toContainText("1 720");
  await expect(page.locator("#month-draft-payouts")).toBeVisible();
  await expect(page.getByRole("button", { name: "Обновить прогноз Т-Инвест" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Календарь выплат", exact: true })).toBeVisible();
  await expect(
    page.getByRole("region", { name: "Долговечный разбор источника", exact: true }),
  ).toHaveCount(0);
  await expect(page.locator('input[type="file"]')).toHaveCount(0);
  await page.screenshot({
    path: testInfo.outputPath("month-saved-draft-payouts.png"),
    fullPage: true,
  });
  await page.getByText("Добавить фактическую выплату вручную", { exact: true }).click();
  await page.locator("#payout-act-gross").fill("100");
  await nav.getByRole("link", { name: /Счета и позиции/ }).click();
  await expect(page.getByRole("alertdialog")).toHaveCount(1);
  await expect(page.getByRole("alertdialog")).toContainText("Несохранённые изменения");
  await page.getByRole("button", { name: "Остаться", exact: true }).click();
  await expect(page.locator("#payout-act-gross")).toHaveValue("100");
  await nav.getByRole("link", { name: /Счета и позиции/ }).click();
  await page.getByRole("button", { name: "Перейти без сохранения" }).click();
  await expect(page).toHaveURL(/panel=positions/);
  await page.goBack();
  await expect(page).toHaveURL(/panel=payouts/);
  await expect(page).toHaveURL(/payout_as_of=2030-04-30/);
  await nav.getByRole("link", { name: /Брокерские выписки/ }).click();
  await expect(technicalDetailsSummary).toBeVisible();
  if (!(await technicalDetails.evaluate((element) => (element as HTMLDetailsElement).open)))
    await technicalDetailsSummary.click();
  await expect(dates).toBeVisible();
  await expect(dates).toHaveValue("2030-04-30");
  expect(previewBodies).toHaveLength(0);
  expect(writes).toEqual([]);
});

test("ui-v2 Month payout entry keeps CLOSED records read-only without background writes", async ({
  page,
}) => {
  const writes: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/") && request.method() !== "GET")
      writes.push(request.url());
  });
  await installMonthUx(page, "closed");
  await page.goto("/v2/close?month=7&panel=payouts");
  await expect(page.getByRole("heading", { name: "Фактические выплаты" })).toBeVisible();
  await expect(page.locator("#month-accepted-payouts")).toContainText("860");
  await expect(page.locator("#payout-act-gross")).toHaveCount(0);
  await expect(page.locator("#payout-exp-gross")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Добавить выплату", exact: true })).toHaveCount(0);
  await expect(page.locator("#month-draft-payouts")).not.toBeVisible();
  await page.getByText("Прогноз и календарь выплат", { exact: true }).click();
  await expect(page.locator("#month-draft-payouts")).toBeVisible();
  await expect(page.getByRole("button", { name: "Обновить прогноз Т-Инвест" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Календарь выплат", exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Фактические выплаты" })).toBeVisible();
  expect(writes).toEqual([]);
});

test("ui-v2 Month UX legacy same-panel discard resets the manual draft and guard", async ({
  page,
}) => {
  await installMonthUx(page);
  await page.goto("/v2/close?month=7&section=payouts");
  await page.getByText("Добавить фактическую выплату вручную", { exact: true }).click();
  await page.locator("#payout-act-gross").fill("123");
  const nav = page.getByRole("navigation", { name: "Разделы месяца" });
  await nav.getByRole("link", { name: /^Выплаты/ }).click();
  await page.getByRole("button", { name: "Перейти без сохранения" }).click();
  await expect(page).toHaveURL(/panel=payouts/);
  await page.getByText("Добавить фактическую выплату вручную", { exact: true }).click();
  await expect(page.locator("#payout-act-gross")).toHaveValue("");
  await page.locator("#payout-act-gross").fill("456");
  await nav.getByRole("link", { name: /Счета и позиции/ }).click();
  await expect(page.getByRole("alertdialog")).toHaveCount(1);
  await page.getByRole("button", { name: "Остаться", exact: true }).click();
  await expect(page.locator("#payout-act-gross")).toHaveValue("456");
});

test("month sources collapse historical overlaps and isolate saved draft payouts @viewport-owned", async ({
  page,
}, testInfo) => {
  const calls = await installMonthUx(page);
  const sources = [
    { id: 1, covered_from: "2030-05-01", covered_to: "2030-05-31" },
    { id: 2, covered_from: "2029-01-01", covered_to: "2030-05-05" },
    { id: 3, covered_from: "2030-04-01", covered_to: "2030-04-30" },
  ].map((period) => ({
    ...period,
    head_seq: 1,
    manifest_digest: "a".repeat(64),
    observations: [],
    exceptions: [],
    state: { reporting_month_id: null, account_id: null, default_enabled: true, overrides: {} },
    document: { filename_account: "SYNTH-01", source_accounts: ["SYNTH-01-000"] },
    proposals: [],
    history: [],
    finance_link: null,
  }));
  await page.route("**/api/broker-months/intakes*", (route) =>
    route.fulfill({
      json: sources.filter(
        (source) =>
          !new URL(route.request().url()).searchParams.has("reporting_month_id") ||
          source.covered_to >= "2030-05-01",
      ),
    }),
  );
  for (const width of [1440, 1280]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/v2/close?month=7&panel=brokers");
    const sourceDetails = page.getByTestId("broker-sources-technical-details");
    const sourceDetailsSummary = sourceDetails.locator(":scope > summary");
    await expect(sourceDetailsSummary).toBeVisible();
    await expect(sourceDetails).not.toHaveAttribute("open");
    await sourceDetailsSummary.focus();
    await page.keyboard.press("Enter");
    await expect(sourceDetails).toHaveAttribute("open", "");
    await expect(
      page.getByRole("list", { name: "Источники и исключения месяца" }).getByRole("listitem"),
    ).toHaveCount(1);
    const historical = page.getByText("Исторические и частичные пересечения · 1");
    await expect(historical.locator("..")).not.toHaveAttribute("open");
    await expect(page.getByRole("button", { name: "Разобрать и исправить #2" })).not.toBeVisible();
    await expect(page.getByRole("button", { name: "Разобрать и исправить #3" })).toHaveCount(0);
    await page.screenshot({
      path: testInfo.outputPath(`month-sources-${width}.png`),
      fullPage: true,
    });
    await historical.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("button", { name: "Разобрать и исправить #2" })).toBeVisible();
    await page
      .getByRole("navigation", { name: "Разделы месяца" })
      .getByRole("link", { name: /^Выплаты/ })
      .click();
    await expect(page.locator("#month-draft-payouts")).toBeVisible();
    await expect(page.getByRole("button", { name: "Обновить прогноз Т-Инвест" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Календарь выплат", exact: true })).toBeVisible();
    await expect(page.locator('input[type="file"]')).toHaveCount(0);
    await expect(page.getByLabel("Сохранённый разбор")).toHaveCount(0);
    await page.screenshot({
      path: testInfo.outputPath(`month-payouts-${width}.png`),
      fullPage: true,
    });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
      true,
    );
  }
  expect(calls.every((call) => call.startsWith("GET "))).toBe(true);
});

test("cash table fits the month workspace with a long amount", async ({ page }) => {
  await installApi(page);
  await page.route("**/api/cash-balances?**", (route) =>
    route.fulfill({
      json: [
        {
          id: 41,
          reporting_month_id: 7,
          account_id: null,
          name: "Синтетический кошелёк",
          amount: { amount: "123456789012.34", currency: "RUB" },
          currency: "RUB",
          include_in_capital: true,
          notes: null,
        },
      ],
    }),
  );
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/v2/close?month=7&panel=assets");
  const table = page.locator(".month-cash-table");
  await expect(table).toBeVisible();
  const row = table.getByRole("row").nth(1);
  const amount = row.getByRole("cell").nth(1);
  await expect(amount).toContainText(/123\s*456\s*789\s*012,34\s*₽/);
  const dimensions = await table.evaluate((element) => {
    const wrap = element.parentElement;
    const cell = element.querySelector("tbody td.num");
    if (!wrap || !cell) throw new Error("Cash table is missing its wrapper or amount cell");
    const cellBox = cell.getBoundingClientRect();
    const tableBox = element.getBoundingClientRect();
    return {
      scroll: wrap.scrollWidth,
      width: wrap.clientWidth,
      cellWidth: cell.scrollWidth,
      visibleCell: cell.clientWidth,
      left: cellBox.left,
      right: cellBox.right,
      tableLeft: tableBox.left,
      tableRight: tableBox.right,
    };
  });
  expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width + 1);
  expect(dimensions.cellWidth).toBeLessThanOrEqual(dimensions.visibleCell + 1);
  expect(dimensions.left).toBeGreaterThanOrEqual(dimensions.tableLeft);
  expect(dimensions.right).toBeLessThanOrEqual(dimensions.tableRight + 1);
});

test("monthly payout check opens on demand in a closed month @viewport-owned", async ({
  page,
}, info) => {
  await installMonthUx(page, "closed");
  const methods: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) methods.push(request.method());
  });
  let reads = 0;
  await page.route("**/api/months/7/payout-review", (route) => {
    reads++;
    return route.fulfill({
      json: {
        month_id: 7,
        snapshot_date: "2030-05-31",
        forecast_as_of: "2030-04-30",
        note: null,
        rows: [
          {
            row_id: "coupon-1",
            account_id: 11,
            account_name: "Брокерский счёт",
            instrument_id: 21,
            instrument_name: "Учебный выпуск 001Р-01",
            isin: "RU0000000001",
            kind: "coupon",
            expected_date: "2030-05-22",
            record_date: "2030-05-20",
            planned_quantity: "10",
            eligible_quantity: "15",
            planned: uxMoney("200.00"),
            expected: uxMoney("300.00"),
            actual: uxMoney("300.00"),
            net_received: uxMoney("261.00"),
            basis: "gross",
            status: "adjusted",
            explanation: "Пять бумаг поступили до даты фиксации.",
            action: null,
          },
          {
            row_id: "coupon-2",
            account_id: 11,
            account_name: "Брокерский счёт",
            instrument_id: 22,
            instrument_name: "Учебный выпуск 001Р-02",
            isin: "RU0000000002",
            kind: "coupon",
            expected_date: "2030-05-03",
            record_date: "2030-04-30",
            planned_quantity: "10",
            eligible_quantity: "12",
            planned: uxMoney("200.00"),
            expected: uxMoney("240.00"),
            actual: null,
            net_received: uxMoney("240.00"),
            basis: "gross",
            status: "credit_matched",
            explanation: "Начисление до налога и удержание отдельно не подтверждены.",
            action: null,
          },
        ],
      },
    });
  });
  await page.goto("/v2/data/months/7?section=payouts");
  const check = page.getByText("Сверить ожидаемые выплаты", { exact: true });
  await check.focus();
  expect(reads).toBe(0);
  await check.press("Enter");
  const matched = page.getByText(/Сошлось после пересчёта/);
  await matched.focus();
  await matched.press("Space");
  await expect(page.getByText("Пять бумаг поступили до даты фиксации.")).toBeVisible();
  await expect(page.getByText(/Зачислено после налога 261/)).toBeVisible();
  const credit = page.getByText("Сумма зачисления совпала · 1");
  await credit.focus();
  await credit.press("Enter");
  await expect(page.getByText("План и расчёт до налога")).toBeVisible();
  await expect(page.getByText("Зачислено", { exact: true }).locator("..")).toContainText("240");
  await expect(page.getByText(/удержание отдельно не подтверждены/)).toBeVisible();
  for (const width of [1280, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expectNoTableOverflow(page);
  }
  expect(reads).toBe(1);
  expect(methods.every((m) => m === "GET")).toBe(true);
  await page
    .locator("#month-accepted-payouts > details")
    .filter({ has: check })
    .screenshot({ path: info.outputPath("payout-check.png") });
});

test("closed month internal panels fit all desktop widths and zoom @viewport-owned", async ({
  page,
}, info) => {
  test.setTimeout(180000);
  const writes: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/") && request.method() !== "GET")
      writes.push(request.url());
  });
  await installMonthUx(page, "closed");
  await page.route("**/api/deposits?*", (route) =>
    route.fulfill({
      json: ["100000.00", "900000.00"].map((amount, index) => ({
        id: 71 + index,
        reporting_month_id: 7,
        account_id: 11,
        name: `Синтетический вклад ${index + 1}`,
        deposit_type: "deposit",
        balance: uxMoney(amount),
        annual_rate: "14.01",
        expected_monthly_interest: uxMoney("1234.00"),
        actual_interest_received: uxMoney("1000.00"),
      })),
    }),
  );
  await page.route("**/api/debts?*", (route) =>
    route.fulfill({
      json: [
        {
          id: 81,
          reporting_month_id: 7,
          name: "Синтетическая карта",
          debt_type: "credit_card",
          current_balance: uxMoney("120000.00"),
          annual_rate: null,
          next_due_date: null,
          contract_end_date: null,
          linked_account_id: null,
          include_in_liquid_capital: true,
          notes: null,
        },
      ],
    }),
  );
  await page.route("**/api/expenses?*", (route) =>
    route.fulfill({
      json: [
        {
          id: 91,
          reporting_month_id: 7,
          category: "Синтетические обязательные расходы",
          expense_type: "mandatory",
          amount: uxMoney("50000.00"),
          notes: null,
        },
        {
          id: 92,
          reporting_month_id: 7,
          category: "Синтетические прочие расходы",
          expense_type: "other",
          amount: uxMoney("7000.00"),
          notes: null,
        },
      ],
    }),
  );
  for (const width of [1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 1000 });
    for (const zoom of [1, 1.25]) {
      for (const panel of [
        "general",
        "income",
        "assets",
        "liabilities",
        "budget",
        "brokers",
        "payouts",
        "note",
      ]) {
        await page.goto(`/v2/close?month=7&panel=${panel}`);
        await page.evaluate((value) => {
          document.documentElement.style.zoom = String(value);
        }, zoom);
        const area = page.locator("#month-work-area");
        await expect(area).toBeVisible();
        if (panel === "brokers")
          await expect(
            area.getByText("Месяц закрыт · только просмотр", { exact: true }),
          ).toHaveCount(1);
        else
          await expect(
            area.getByText("Месяц закрыт — только просмотр.", { exact: true }),
          ).toHaveCount(1);
        await expect(area.getByRole("link", { name: "← К месяцу", exact: true })).toHaveCount(1);
        await expect(
          area.getByRole("button", { name: /Изменить|Удалить|Отвязать|Действия для/ }),
        ).toHaveCount(0);
        if (panel === "assets") {
          const table = area.locator(".month-deposits-table");
          await expect(table).toBeVisible();
          await expect(table.getByRole("columnheader", { name: "Тип", exact: true })).toHaveCount(
            0,
          );
          await expect(table.getByRole("row").nth(1)).toContainText("Синтетический вклад 2");
          await expect(table).toContainText("14,01%");
        }
        if (panel === "payouts") {
          await expect(area.getByRole("table").first()).toBeVisible();
          await expect(
            area.getByRole("columnheader", { name: "До налога, ₽", exact: true }),
          ).toHaveCount(0);
          await expect(page.locator("#month-panel-total")).toContainText("860");
        }
        await expectNoTableOverflow(page);
        if (width === 1280 && zoom === 1.25)
          await page.screenshot({
            path: info.outputPath(`closed-${panel}-${width}-${zoom}.png`),
            fullPage: true,
          });
      }
    }
  }
  expect(writes).toEqual([]);
});

test("closed statement remarks and file counts stay explicit at desktop zoom @viewport-owned", async ({
  page,
}, info) => {
  const workflow = makeUiV2Workflow();
  if (!workflow.final_review.available) throw new Error("Missing final review");
  workflow.final_review.close_readiness.items = Array.from({ length: 7 }, (_, index) => ({
    severity: "warning",
    code: "commission_basis_unresolved",
    context: {},
    message: `Синтетический счёт ${index}: не подтверждено, включена ли комиссия в сумму сделки. Проверь подробности в разделе «Месяц → Брокерские выписки».`,
  }));
  const calls = await installApi(page, { workflow });
  await page.route("**/api/broker-months/intakes?*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/months/7/broker-sources", (route) =>
    route.fulfill({
      json: {
        reporting_month_id: 7,
        status: "ok",
        confirmation_count: 0,
        severity: null,
        financial_effects: 0,
        items: ["SYNTHETIC-A", "SYNTHETIC-B", null].map((account, index) => ({
          document_sha256: `synthetic-${index}`,
          filename_digest: `name-${index}`,
          intake_id: account ? index + 1 : null,
          kind: account ? "mybroker_xml" : "income_pdf",
          slot: account ?? "pdf",
          source_accounts: account ? [account] : [],
          covered_from: "2030-04-01",
          covered_to: "2030-04-30",
          state: "financial_data_accepted",
          exceptions: [],
          review_issues: [],
          head_seq: 1,
          request_ids: [],
        })),
      },
    }),
  );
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
    await page.goto("/v2/close?month=7&panel=brokers");
    await page.evaluate((value) => {
      document.documentElement.style.zoom = String(value);
    }, zoom);
    await expect(page.locator("#month-panel-total")).toHaveCount(0);
    const files = page.getByRole("region", { name: "Файлы месяца" });
    await expect(files.getByRole("row")).toHaveCount(4);
    const depositoryPdf = files.getByRole("row").filter({ hasText: "Депозитарный отчёт" });
    await expect(depositoryPdf.locator("strong")).toHaveText("Депозитарный отчёт");
    await expect(files.getByText("Принят", { exact: true })).toHaveCount(3);
    const details = page.getByTestId("broker-sources-technical-details");
    const summary = details.locator(":scope > summary");
    await expect(details).not.toHaveAttribute("open");
    await summary.click();
    const remarks = page.getByRole("region", { name: "Замечания к выпискам" });
    await expect(remarks.getByRole("heading")).toHaveText("Замечания к выпискам");
    await expect(remarks.getByRole("listitem")).toHaveCount(7);
    await expect(page.locator('input[type="file"]')).toHaveCount(0);
    await expectNoTableOverflow(page);
    await page.screenshot({
      path: info.outputPath(`closed-statements-${width}-${zoom}.png`),
      fullPage: true,
    });
  }
  expect(calls.every((call) => call.startsWith("GET "))).toBe(true);
});

test("month forms inline inputs fit desktop zoom and 720px with visible keyboard focus @viewport-owned", async ({
  page,
}, info) => {
  test.setTimeout(180_000);
  await installMonthUx(page);
  await page.route("**/api/deposits?*", (route) =>
    route.fulfill({
      json: Array.from({ length: 5 }, (_, index) => ({
        id: 71 + index,
        reporting_month_id: 7,
        account_id: 11,
        name: `Синтетический длинный вклад ${index + 1}`,
        deposit_type: index === 0 ? "savings" : "deposit",
        balance: uxMoney("540000.00"),
        annual_rate: "14.01",
        expected_monthly_interest: uxMoney("1234.00"),
        actual_interest_received: uxMoney("1000.00"),
        updated_at: "2030-05-31T00:00:00",
      })),
    }),
  );
  for (const width of [1024, 1280, 1440, 1920]) {
    for (const zoom of [1, 1.25]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.goto("/v2/close?month=7&panel=assets");
      await page.evaluate((scale) => {
        document.documentElement.style.zoom = String(scale);
      }, zoom);
      const area = page.locator("#month-work-area");
      await expect(area.getByRole("textbox")).toHaveCount(10);
      await expect(page.getByLabel("Название вклада", { exact: true })).toHaveCount(0);
      await expectNoTableOverflow(page);
      const table = area.locator(".month-deposits-table");
      expect(await table.locator("tbody").evaluate((node) => getComputedStyle(node).display)).toBe(
        "table-row-group",
      );
      if (width === 1440 && zoom === 1) {
        expect(
          await area.evaluate((node) => node.getBoundingClientRect().height),
        ).toBeLessThanOrEqual(1100);
        await area.evaluate((node) => {
          node.style.maxWidth = "720px";
          node.style.fontFamily = "Arial, sans-serif";
        });
        await expectNoTableOverflow(page);
        await page
          .getByRole("button", {
            name: "Действия для вклада «Синтетический длинный вклад 1»",
            exact: true,
          })
          .click();
        await page.getByRole("menuitem", { name: "Изменить", exact: true }).click();
        await expect(page.getByLabel("Название — Синтетический длинный вклад 1")).toBeFocused();
        await expectNoTableOverflow(page);
        await page.keyboard.press("Escape");
        await expect(
          page.getByRole("button", {
            name: "Действия для вклада «Синтетический длинный вклад 1»",
            exact: true,
          }),
        ).toBeFocused();
      }
      await page.screenshot({
        path: info.outputPath(`month-inline-${width}-${zoom}.png`),
        fullPage: true,
      });
      await page.goto("/v2/close?month=7&panel=income");
      await page.evaluate((scale) => {
        document.documentElement.style.zoom = String(scale);
      }, zoom);
      const gross = page.getByLabel("Зарплата до вычета налогов", { exact: true });
      await expect(gross).toBeVisible();
      expect(
        await gross.evaluate(
          (node) =>
            node.getBoundingClientRect().width /
            Number(getComputedStyle(document.documentElement).zoom),
        ),
      ).toBeLessThanOrEqual(200);
      await gross.focus();
      expect(
        await gross.evaluate(
          (node, scale) => Number.parseFloat(getComputedStyle(node).outlineWidth) * scale,
          zoom,
        ),
      ).toBeGreaterThanOrEqual(3);
      await page.getByText("Добавить другой доход", { exact: true }).focus();
      expect(
        await page
          .getByText("Добавить другой доход", { exact: true })
          .evaluate(
            (node, scale) => Number.parseFloat(getComputedStyle(node).outlineWidth) * scale,
            zoom,
          ),
      ).toBeGreaterThanOrEqual(3);
      await expectNoTableOverflow(page);
    }
  }
});

test("ui-v2 mobile positions keep values, editing and deposit cards bounded @viewport-owned", async ({
  page,
}, info) => {
  await installMonthUx(page);
  await page.route("**/api/accounts", (route) =>
    route.fulfill({
      json: [uxAccount, { ...uxAccount, id: 12, name: "Синтетический ИИС", account_type: "iis" }],
    }),
  );
  await page.route("**/api/positions?*", (route) =>
    route.fulfill({
      json: [
        {
          id: 31,
          reporting_month_id: 7,
          account_id: 11,
          instrument_id: 21,
          quantity: "3.000000",
          average_cost_per_unit: uxMoney("12345.67"),
          market_price_per_unit: uxMoney("13456.78"),
          market_value: uxMoney("40370.34"),
          cost_basis: uxMoney("37037.01"),
          unrealized_result: uxMoney("3333.33"),
          accrued_interest: uxMoney("12.34"),
          price_source: "manual",
          price_date: "2030-05-31",
        },
        {
          id: 32,
          reporting_month_id: 7,
          account_id: 12,
          instrument_id: 21,
          quantity: "3.000000",
          average_cost_per_unit: null,
          market_price_per_unit: null,
          market_value: uxMoney("40370.34"),
          cost_basis: null,
          unrealized_result: null,
          accrued_interest: null,
          price_source: "broker_statement_native",
          price_date: "2030-05-31",
        },
      ],
    }),
  );
  for (const width of [375, 430]) {
    await page.setViewportSize({ width, height: 812 });
    await page.goto("/v2/close?month=7&panel=positions");
    const area = page.locator("#month-work-area");
    const row = area.locator("tbody tr").first();
    await expect(row).toContainText("40 370");
    expect(await row.evaluate((el) => getComputedStyle(el).display)).toBe("grid");
    // The native row keeps its percentage below the value, without empty price cells.
    const nativeShare = area.locator('[class*="mobileShare"]');
    await expect(nativeShare).toHaveCount(1);
    expect(await nativeShare.evaluate((el) => getComputedStyle(el).gridColumnStart)).toBe("2");
    expect(await nativeShare.evaluate((el) => getComputedStyle(el).gridRowStart)).toBe("2");
    const price = area.getByRole("textbox", { name: /^Цена позиции/ });
    await price.fill("14000");
    await expect(page.getByRole("button", { name: "Сохранить цены" })).toBeVisible();
    await price.press("Escape");
    await expect(price).toHaveValue("13456.78");
    await expectNoTableOverflow(page);
    await page.screenshot({
      path: info.outputPath(`mobile-positions-${width}.png`),
      fullPage: true,
    });
    await page.goto("/v2/close?month=7&panel=assets");
    await expect(page.getByRole("heading", { name: /Депозиты/ }).first()).toBeVisible();
    await expectNoTableOverflow(page);
    await page.screenshot({
      path: info.outputPath(`mobile-deposits-${width}.png`),
      fullPage: true,
    });
  }
});

test("month positions keep three manual rows compact, disclosures explicit and prices cancellable @viewport-owned", async ({
  page,
}, info) => {
  test.setTimeout(180_000);
  await installMonthUx(page);
  await page.route("**/api/positions?*", (route) =>
    route.fulfill({
      json: Array.from({ length: 3 }, (_, index) => ({
        id: 31 + index,
        reporting_month_id: 7,
        account_id: 11,
        instrument_id: 21,
        quantity: "3.000000",
        average_cost_per_unit: uxMoney("12345.67"),
        market_price_per_unit: uxMoney("13456.78"),
        market_value: uxMoney("40370.34"),
        cost_basis: uxMoney("37037.01"),
        unrealized_result: uxMoney("3333.33"),
        accrued_interest: index === 0 ? uxMoney("12.34") : null,
        price_source: "manual",
        price_date: index === 0 ? "2030-04-30" : "2030-05-31",
      })),
    }),
  );
  for (const width of [1024, 1280, 1440, 1920]) {
    for (const zoom of [1, 1.25]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/v2/close?month=7&panel=positions");
      await page.evaluate((scale) => {
        document.documentElement.style.zoom = String(scale);
      }, zoom);
      const area = page.locator("#month-work-area");
      await expect(area.getByRole("textbox", { name: /^Цена позиции/ })).toHaveCount(3);
      await expect(page.getByLabel("Название инструмента")).not.toBeVisible();
      await expect(page.getByLabel("Количество", { exact: true })).not.toBeVisible();
      await expect(page.getByRole("button", { name: "Обновить котировки" })).not.toBeVisible();
      await expectNoTableOverflow(page);
      const sidebar = page
        .getByRole("complementary")
        .filter({ has: page.getByRole("navigation", { name: "Основная навигация" }) });
      const refresh = sidebar.getByRole("button", { name: "Обновить", exact: true });
      await expect(refresh).toBeVisible();
      await expect(refresh).toBeInViewport();
      await expect(page.getByRole("heading", { level: 1 })).toBeInViewport();
      if (width === 1440 && zoom === 1) {
        expect(
          await area.evaluate((node) => node.getBoundingClientRect().bottom),
        ).toBeLessThanOrEqual(900);
        await area.evaluate((node) => {
          node.style.maxWidth = "720px";
          node.style.fontFamily = "Arial, sans-serif";
        });
        await expectNoTableOverflow(page);
        const heights = await area
          .locator("tbody tr")
          .evaluateAll((rows) => rows.map((row) => row.getBoundingClientRect().height));
        expect(Math.max(...heights)).toBeLessThanOrEqual(48);
        const price = area.getByRole("textbox", { name: /^Цена позиции/ }).first();
        await price.fill("14000");
        await expect(page.getByRole("button", { name: "Сохранить цены" })).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(price).toHaveValue("13456.78");
        await expect(page.getByRole("button", { name: "Сохранить цены" })).toHaveCount(0);
        await page.getByRole("button", { name: "+ Добавить позицию" }).click();
        await expect(page.getByLabel("Количество", { exact: true })).toBeVisible();
        await expect(page.getByLabel("НКД (облигации, необязательно)")).not.toBeVisible();
        await expectNoTableOverflow(page);
      }
      await page.screenshot({
        path: info.outputPath(`month-positions-${width}-${zoom}.png`),
        fullPage: true,
      });
    }
  }
});
