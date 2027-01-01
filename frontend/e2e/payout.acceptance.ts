import { type APIRequestContext, expect, type Page, test } from "@playwright/test";
import type { PayoutCalendarMonth } from "../src/api/payouts";

async function openForecastDetails(page: Page) {
  await page.getByRole("button", { name: "Подробности", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Подробности прогноза" })).toBeVisible();
}

async function selectWithManual(page: Page, manualId: number, decision = "count_manual") {
  await openForecastDetails(page);
  await page.getByRole("button", { name: "Проверить в Т-Инвестициях" }).click();
  await expect(page.getByText(/Возможный ручной дубль/)).toBeVisible();
  await page.getByRole("button", { name: "Развернуть всё" }).click();
  await page.getByLabel("Решение для дубля 1").selectOption(decision);
  await page.getByLabel("Ручная запись для дубля 1").selectOption(String(manualId));
  await page.getByRole("button", { name: "Выбрать доступные" }).click();
}

async function confirmBulk(page: Page, groups: number) {
  await page.getByRole("button", { name: "Применить выбранные", exact: true }).click();
  await page.getByRole("button", { name: `Подтвердить выбор (${groups} групп)` }).click();
}

test("individual Apply confirms through the real API and reload never submits", async ({
  page,
  request,
}) => {
  const created = await request.post("/api/months", {
    data: { year: 2037, month: 5, snapshot_date: "2037-05-12" },
  });
  expect(created.ok()).toBe(true);
  const month = await created.json();
  const position = await request.post("/api/positions", {
    data: {
      reporting_month_id: month.id,
      account_id: 1,
      instrument_id: 1,
      quantity: "2.000000",
      average_cost_per_unit: { amount: "100.00", currency: "RUB" },
      market_price_per_unit: { amount: "101.00", currency: "RUB" },
      price_date: "2037-05-12",
    },
  });
  expect(position.ok()).toBe(true);
  const posts: string[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/payout-apply")) posts.push(request.url());
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/v2/data/payouts?month=${month.id}`);
  await expect(page.getByRole("heading", { name: "Прогноз на 12 месяцев" })).toBeVisible();
  await expect(
    page.getByText("Расписание выплат по бумагам недоступно", { exact: true }).first(),
  ).toBeVisible();
  expect(posts).toEqual([]);
  await openForecastDetails(page);
  await page.getByRole("button", { name: "Проверить выплаты T-Invest" }).click();
  await expect(page.getByText("Новая", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: /Применить выбранные \(1\)/ }).click();
  expect(posts).toEqual([]);
  await page.getByRole("button", { name: "Применить (1)", exact: true }).click();
  await expect(page.getByText(/Применено выплат: 1/)).toBeVisible();
  expect(posts).toHaveLength(1);
  const calendar: PayoutCalendarMonth[] = await (
    await request.get(`/api/payouts/calendar?month_id=${month.id}&forecast_version=v1`)
  ).json();
  const providers = calendar
    .flatMap((entry) => entry.items)
    .filter((entry) => entry.source_kind === "provider");
  expect(providers).toHaveLength(1);
  expect(providers[0].expected_net_amount.amount).toBe("50.00");
  expect(providers[0].payout_comparison?.market_percent).toBe("24.75");
  expect(await (await request.get(`/api/investment-flows?month_id=${month.id}`)).json()).toEqual(
    [],
  );
  const summary = page.waitForResponse(
    (response) => response.url().includes("/api/payouts/calendar?") && response.ok(),
  );
  await page.reload();
  await expect(page.getByRole("heading", { name: "Прогноз на 12 месяцев" })).toBeVisible();
  await expect(page.getByText(/последняя известная выплата 15\.06\.2037/)).toBeVisible();
  await expect(page.getByText(/График неполный/).first()).toBeVisible();
  const [bucket] = await (await summary).json();
  const [row] = bucket.items;
  expect(row.payout_comparison).toBeNull();
  expect(row.comparison_key).toBeTruthy();
  const detail = page.waitForResponse(
    (response) => response.url().includes("/api/payouts/calendar/comparison?") && response.ok(),
  );
  await page.getByText("Доли купона").press("Enter");
  await expect(page.getByText(/К рыночной оценке на/)).toContainText("24,75%");
  expect(await (await detail).json()).toEqual({
    comparison_key: row.comparison_key,
    comparison: providers[0].payout_comparison,
  });
  expect(posts).toHaveLength(1);
  await expect(page.getByRole("button", { name: /Применить выбранные \(1\)/ })).toHaveCount(0);
});

for (const [monthId, decision] of [
  [6, "count_provider"],
  [7, "keep_both"],
] as const) {
  test(`real authoritative reconciliation ${decision}`, async ({ page, request }) => {
    await page.goto(`/v2/data/payouts?month=${monthId}`);
    await selectWithManual(page, monthId, decision);
    await confirmBulk(page, 2);
    await expect(page.getByText(/Подтверждено: 2 из 2/)).toBeVisible();
    const calendar = await (
      await request.get(`/api/payouts/calendar?month_id=${monthId}&forecast_version=v1`)
    ).json();
    const rows = calendar.flatMap((month: { items: unknown[] }) => month.items);
    expect(
      rows.filter((row: { source_kind: string }) => row.source_kind === "manual"),
    ).toHaveLength(decision === "keep_both" ? 1 : 0);
    const manual = await (
      await request.get(`/api/expected-flows?month_id=${monthId}&forecast_version=v1`)
    ).json();
    expect(manual[0].expected_net_amount.amount).toBe("999.00");
    expect(manual[0].is_confirmed).toBe(false);
  });
}

test("linked manual revision confirms before the next group using real receipts and calendars", async ({
  page,
  request,
}) => {
  await page.route("**/api/months/3/payout-batch-preview", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    // Review the linked instrument first to prove continuation after its revision.
    body.items.reverse();
    await route.fulfill({ response, json: body });
  });
  const receipts: { items: { reconciliation_id: number | null }[] }[] = [];
  page.on("response", async (response) => {
    if (response.url().endsWith("/payout-apply")) receipts.push(await response.json());
  });
  await page.goto("/v2/data/payouts?month=3");
  await selectWithManual(page, 3);
  await confirmBulk(page, 2);
  await expect(page.getByText(/Подтверждено: 2 из 2/)).toBeVisible();
  await page.getByRole("button", { name: "Проверить в Т-Инвестициях" }).click();
  await expect(page.getByText(/Изменена: проверь детали/).first()).toBeVisible();
  await page.getByRole("button", { name: "Выбрать доступные" }).click();
  await expect(page.getByText("Выбрано событий: 2")).toBeVisible();
  await confirmBulk(page, 2);
  await expect(page.getByText(/Подтверждено: 2 из 2/)).toBeVisible();
  expect(receipts).toHaveLength(4);
  expect(receipts[2].items[0].reconciliation_id).toBe(receipts[0].items[0].reconciliation_id);
  expect(receipts[2].items[0].reconciliation_id).not.toBeNull();
  const calendar = await (
    await request.get("/api/payouts/calendar?month_id=3&forecast_version=v1")
  ).json();
  expect(
    calendar
      .flatMap((month: { items: { expected_date: string }[] }) => month.items)
      .some((row: { expected_date: string }) => row.expected_date === "2032-06-16"),
  ).toBe(true);
  expect(await (await request.get("/api/investment-flows?month_id=3")).json()).toEqual([]);
});

test("real provider failure keeps earlier confirmation and stops the frozen bulk", async ({
  page,
  request,
}) => {
  const posts: string[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/payout-apply")) posts.push(request.url());
  });
  await page.goto("/v2/data/payouts?month=4");
  await selectWithManual(page, 4);
  await confirmBulk(page, 2);
  await expect(page.getByText(/Отклонено без сохранения · версия/)).toBeVisible();
  await expect(page.getByText(/Подтверждено: 1 из 2/)).toBeVisible();
  expect(posts).toHaveLength(2);
  const calendar = await (
    await request.get("/api/payouts/calendar?month_id=4&forecast_version=v1")
  ).json();
  expect(
    calendar
      .flatMap((month: { items: { source_kind: string }[] }) => month.items)
      .filter((row: { source_kind: string }) => row.source_kind === "provider"),
  ).toHaveLength(1);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Прогноз на 12 месяцев" })).toBeVisible();
  expect(posts).toHaveLength(2);
});

test("committed response loss never retries; reload needs fresh preview and explicit reconfirmation", async ({
  page,
}) => {
  let first = true;
  const posts: string[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/payout-apply")) posts.push(request.url());
  });
  await page.route("**/api/months/5/payout-apply", async (route) => {
    if (first) {
      first = false;
      await route.fetch(); // Real SQLite commit, then lose only the browser reply.
      await route.abort("failed");
    } else await route.continue();
  });
  await page.goto("/v2/data/payouts?month=5");
  await selectWithManual(page, 5);
  await confirmBulk(page, 2);
  await expect(page.getByText(/Результат неизвестен · версия/)).toBeVisible();
  await expect(page.getByText(/Запрос не отправлен · версия/)).toBeVisible();
  expect(posts).toHaveLength(1);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Прогноз на 12 месяцев" })).toBeVisible();
  expect(posts).toHaveLength(1);
  await selectWithManual(page, 5);
  await expect(page.getByText("Уже сохранено; повторно не отправляется.").first()).toBeVisible();
  expect(posts).toHaveLength(1);
  await confirmBulk(page, 1);
  await expect(page.getByText(/Подтверждено: 1 из 1/)).toBeVisible();
  expect(posts).toHaveLength(2);
});

for (const width of [1366]) {
  test(`synthetic real-backend payout journey ${width}px`, async ({ page, request }, testInfo) => {
    const monthId = width === 1366 ? 1 : 2;
    const positionId = width === 1366 ? 1 : 5;
    await page.setViewportSize({ width, height: 900 });
    const posts: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "POST") posts.push(request.url());
    });
    await page.goto(
      `/v2/data/payouts?month=${monthId}&from=monthly-close-v2&step=future_payouts&monthId=${monthId}`,
    );
    await expect(page.getByRole("heading", { name: "Прогноз на 12 месяцев" })).toBeVisible();
    expect(posts).toEqual([]);
    await expect(page.getByLabel("PDF отчёта Alfa")).toBeHidden();
    await openForecastDetails(page);
    await page.getByRole("button", { name: "Проверить в Т-Инвестициях" }).click();
    await expect(page.getByText(/Возможный ручной дубль/)).toBeVisible();
    await expect(page.locator(`#payout-group-${positionId}`)).toBeHidden();
    await expect(page.locator(`#payout-group-${positionId + 1}`)).toBeHidden();
    await page.getByRole("button", { name: "Развернуть всё" }).click();
    await page.getByLabel("Решение для дубля 1").selectOption("count_manual");
    await page.getByLabel("Ручная запись для дубля 1").selectOption(String(monthId));
    await page.getByRole("button", { name: "Выбрать доступные" }).click();
    await expect(page.getByText("Выбрано событий: 3")).toBeVisible();
    await page.getByRole("button", { name: "Свернуть всё" }).click();
    await expect(page.getByText(/Возможный ручной дубль/)).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath(`collapsed-${width}.png`), fullPage: true });
    const apply = page.getByRole("button", { name: "Применить выбранные", exact: true });
    await apply.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alertdialog")).toBeVisible();
    await page.keyboard.press("Escape");
    expect(posts.filter((url) => url.endsWith("/payout-apply"))).toHaveLength(0);
    await apply.focus();
    await page.keyboard.press("Enter");
    const confirm = page.getByRole("button", { name: "Подтвердить выбор (2 групп)" });
    await confirm.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByText(/Подтверждено: 2 из 2/)).toBeVisible();
    expect(posts.filter((url) => url.endsWith("/payout-apply"))).toHaveLength(2);
    await page.screenshot({ path: testInfo.outputPath(`confirmed-${width}.png`), fullPage: true });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
    ).toBe(true);
    const actual = await request.get(`/api/investment-flows?month_id=${monthId}`);
    expect(await actual.json()).toEqual([]);
    const manual = await request.get(`/api/expected-flows?month_id=${monthId}&forecast_version=v1`);
    const rows = await manual.json();
    expect(rows).toHaveLength(1);
    expect(rows[0].expected_net_amount.amount).toBe("999.00");
    expect(rows[0].is_confirmed).toBe(false);
    await page.reload();
    await expect(page.getByRole("heading", { name: "Прогноз на 12 месяцев" })).toBeVisible();
    expect(posts.filter((url) => url.endsWith("/payout-apply"))).toHaveLength(2);
    await openForecastDetails(page);
    await page.getByRole("button", { name: "Проверить в Т-Инвестициях" }).click();
    await expect(page.getByText("Уже сохранено; повторно не отправляется.").first()).toBeVisible();
    await expect(page.getByText("Выбрано событий: 0")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Применить выбранные", exact: true }),
    ).toBeDisabled();
    await expect(page.getByRole("link", { name: "Вернуться к закрытию" })).toHaveAttribute(
      "href",
      `/v2/close?month=${monthId}&step=future_payouts`,
    );
  });
}

async function seedPayoutPlan(request: APIRequestContext) {
  const post = async (path: string, data: object) => {
    const response = await request.post(`/api/${path}`, { data });
    expect(response.ok(), await response.text()).toBe(true);
    return response.json();
  };
  const money = (amount: string) => ({ amount, currency: "RUB" });
  const snapshot = "2030-12-31";
  const month = await post("months", { year: 2030, month: 12, snapshot_date: snapshot });
  const instrument = await post("instruments", {
    name: "Бумага для прогноза",
    instrument_type: "bond",
    isin: "RU000A000000",
  });
  const account = await post("accounts", { name: "Второй счёт", account_type: "iis" });
  await post("deposits", {
    reporting_month_id: month.id,
    account_id: 1,
    name: "Вклад с датой",
    deposit_type: "deposit",
    balance: money("100000.00"),
    annual_rate: "12.00",
  });
  for (const [day, kind, id] of [
    ["01-01", "coupon", 1],
    ["01-02", "coupon", 1],
    ["01-02", "coupon", account.id],
    ["01-04", "interest", 1],
    ["01-05", "redemption", 1],
    ["01-06", "coupon", 1],
    ["01-31", "coupon", 1],
    ["02-01", "coupon", 1],
  ]) {
    const amount = kind === "redemption" ? "1000.00" : "100.00";
    await post("expected-flows", {
      reporting_month_id: month.id,
      account_id: id,
      instrument_id: instrument.id,
      flow_type: kind,
      expected_date: `2031-${day}`,
      source_as_of_date: snapshot,
      gross_amount: money(amount),
      expected_tax_amount: money(day === "01-31" ? "13.00" : "0.00"),
      expected_net_amount: money(day === "01-31" ? "87.00" : amount),
      source: "manual",
      forecast_version: "v1",
      is_confirmed: day === "01-02",
    });
  }
  await post("expected-flows", {
    reporting_month_id: month.id,
    account_id: 1,
    instrument_id: instrument.id,
    flow_type: "interest",
    expected_date: "2031-01-06",
    source_as_of_date: snapshot,
    gross_amount: money("777.00"),
    expected_tax_amount: money("0.00"),
    expected_net_amount: money("777.00"),
    source: "manual",
    forecast_version: "v2",
  });
  await post(`months/${month.id}/close`, {});
  return month.id;
}

test("income and payout calendar share dates, identities and full totals on a closed report", async ({
  page,
  request,
}, testInfo) => {
  test.setTimeout(90000);
  const id = await seedPayoutPlan(request);
  await page.clock.setFixedTime(new Date("2031-01-02T12:00:00Z"));
  const writes: string[] = [];
  const errors: string[] = [];
  page.on("request", (request) => {
    if (request.method() !== "GET" && request.url().includes("/api/")) writes.push(request.url());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  const panel = page.getByTestId("income-ladder-panel");
  const forecast = page.getByRole("region", { name: "Основной прогноз" });
  const dates = "02.01.2031 — 31.01.2031 включительно";
  const checkWidth = async () =>
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
    ).toBe(true);
  for (const width of [1280, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.emulateMedia({
      colorScheme: width === 1280 ? "light" : "dark",
      reducedMotion: width === 1280 ? "no-preference" : "reduce",
    });
    await page.goto("/v2/income");
    await expect(panel).toContainText(dates);
    await expect(panel).toContainText("Первые 5 из 6");
    await expect(panel.locator('[data-testid^="income-event-"]')).toHaveCount(5);
    await expect(panel).toContainText("Прогноз дохода ≈ 487 ₽");
    await expect(panel).toContainText("План подтверждён");
    await expect(panel).toContainText("Второй счёт");
    await expect(panel).toContainText("Дата прошла, поступление не подтверждено · 1");
    await checkWidth();
    await panel.screenshot({ path: testInfo.outputPath(`period-${width}.png`) });
    const all = panel.getByRole("link", { name: "Все выплаты →" });
    await all.focus();
    await page.keyboard.press("Enter");
    await expect(forecast).toContainText(dates);
    const table = forecast.getByRole("table", { name: "Выплаты за 30 дней" });
    await expect(table.locator("tbody tr")).toHaveCount(5);
    await expect(table).toContainText("Налог 13 ₽");
    await expect(table).not.toContainText("01.02.2031");
    await expect(
      forecast.getByRole("table", { name: "Возврат капитала за 30 дней" }),
    ).toContainText("1 000 ₽");
    await expect(forecast.locator("dd").first()).toHaveText("≈ 487 ₽");
    await checkWidth();
    await forecast.screenshot({ path: testInfo.outputPath(`calendar-${width}.png`) });
    const security = table.getByRole("link").first();
    await security.hover();
    await security.click();
    await page.waitForURL("**/v2/returns/instrument/RU000A000000?*");
    await page.goBack();
    await expect(forecast).toContainText(dates);
    await page.reload();
    await expect(forecast).toContainText(dates);
    await page.goBack();
    await expect(panel).toContainText(dates);
    const short = panel.getByRole("button", { name: "14 дней" });
    await short.focus();
    await page.keyboard.press("Enter");
    await expect(short).toBeFocused();
    await expect(panel).toContainText("02.01.2031 — 15.01.2031");
    await all.click();
    await expect(forecast.locator("dd").first()).toHaveText("≈ 400 ₽");
    await page.getByRole("link", { name: "Прогноз на момент закрытия" }).click();
    await expect(forecast).toContainText("31.12.2030 — 13.01.2031");
    await expect(forecast.locator("dd").first()).toHaveText("≈ 500 ₽");
    await page.goBack();
    await expect(forecast).toContainText("02.01.2031 — 15.01.2031");
    await forecast.getByRole("button", { name: "От даты отчёта" }).click();
    await expect(forecast).toContainText("31.12.2030 — 13.01.2031");
    await page
      .getByRole("navigation", { name: "Разделы дохода и планов" })
      .getByRole("link", { name: "Обзор" })
      .click();
    await expect(panel).toContainText("31.12.2030 — 13.01.2031");
    await expect(panel).toContainText("Прогноз дохода ≈ 500 ₽");
  }
  await page.route(
    "**/api/months/*/cash-flow-ladder?*",
    (route) => route.fulfill({ status: 503 }),
    { times: 1 },
  );
  await page.goto(`/v2/data/payouts?month=${id}&payoutRange=30`);
  await expect(forecast).toContainText("Оценка процентов и прогноз по дням недоступны");
  await forecast.getByRole("button", { name: "Повторить" }).click();
  await expect(forecast).toContainText(dates);
  await openForecastDetails(page);
  await page.getByLabel("Версия прогноза", { exact: true }).fill("v2");
  await expect(forecast).toContainText(dates);
  await expect(forecast.locator("dd").first()).toHaveText("≈ 777 ₽");
  await page
    .getByRole("navigation", { name: "Разделы дохода и планов" })
    .getByRole("link", { name: "Обзор" })
    .click();
  await expect(panel).toContainText("версия «v2»");
  await expect(panel).toContainText(dates);
  await expect(panel).toContainText("Прогноз дохода ≈ 777 ₽");
  await panel.getByRole("link", { name: "Все выплаты →" }).click();
  await expect(forecast.locator("dd").first()).toHaveText("≈ 777 ₽");
  await expect(forecast).toContainText(dates);
  await page.getByRole("link", { name: "Текущий прогноз" }).click();
  await expect(forecast.locator("dd").first()).toHaveText("≈ 487 ₽");
  expect(writes).toEqual([]);
  expect(errors).toEqual([]);
});
