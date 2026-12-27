import { expect, test, type Page } from "@playwright/test";

test("excluded snapshot on a direct link stays outside returns across reload and Back", async ({
  page,
}) => {
  const back = "/v2/returns/account?scope=source%3A1234567-000&start=2030-03-31&end=2030-04-30";
  const requests: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/instruments/reference/")) requests.push(request.url());
  });
  await page.goto(`/v2/returns/instrument/RU000A000088?back=${encodeURIComponent(back)}`);
  for (const width of [1440, 1280]) {
    await page.setViewportSize({ width, height: 960 });
    if (width === 1280) await page.reload();
    await expect(page.getByRole("heading", { name: "Архивная акция" })).toBeVisible();
    await expect(page.getByText(/исключённых из расчёта доходности/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Повторить" })).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
      width,
    );
  }
  expect(requests).toHaveLength(0);
  const button = page.getByRole("button", { name: "К доходности", exact: true });
  await button.focus();
  await expect(button).toBeFocused();
  await button.press("Enter");
  await expect(page).toHaveURL(back);
});

test("instrument check keeps two synthetic statements separate on reload and retry", async ({
  page,
}, testInfo) => {
  const endpoint = "**/api/returns/instrument-card?*";
  const path = "/v2/returns/instrument/RU000A000000";
  await page.route(endpoint, (route) => route.fulfill({ status: 503, json: {} }));
  await page.goto(path);
  const check = page.getByText("Проверить результат по счетам", { exact: true });
  await expect(page.getByText(/Не удалось загрузить инструмент/)).toBeVisible();
  await expect(check).toHaveCount(0);
  await page.unroute(endpoint);
  await page.getByRole("button", { name: "Повторить", exact: true }).first().click();
  for (const width of [1440, 1280]) {
    await page.setViewportSize({ width, height: 960 });
    if (width === 1280) await page.reload();
    await check.press("Enter");
    await expect(check).toBeFocused();
    const panel = check.locator("..");
    await expect(panel.getByRole("heading", { level: 3 })).toHaveCount(2);
    await expect(panel).toContainText("история с первой покупки");
    await expect(panel).toContainText("Выписки покрывают период не полностью");
    await expect(panel).not.toContainText("сходятся");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
      true,
    );
    await panel.screenshot({ path: testInfo.outputPath(`instrument-check-${width}.png`) });
  }
  await page.getByRole("button", { name: "К доходности" }).click();
  await expect(page).toHaveURL(/\/v2\/returns(\?|$)/);
});

async function accountButton(page: Page, id: string) {
  const context = await (await page.request.get("/api/returns/context")).json();
  const account = context.accounts.find((a: { id: string }) => a.id === id);
  if (account.account_link?.source_account_id)
    return page
      .getByRole("group", { name: "Счета" })
      .locator(`button[title="${account.account_link.source_account_id}"]`);
  return page
    .getByRole("group", { name: "Счета" })
    .getByRole("button", { name: account.label, exact: true });
}

test("basket actual API: all/one/none, signed source-only coverage, separate interest, Back/Reload", async ({
  page,
  request,
}, testInfo) => {
  await page.goto("/v2/returns/account?diagnostics=performance");
  const basket = page.getByRole("region", { name: "Моя доходность" });
  await expect(basket).toHaveCount(0);
  await page
    .getByText("Дополнительная диагностика портфеля за выбранный период", { exact: true })
    .press("Enter");
  await expect(basket.getByRole("checkbox")).toHaveCount(4);
  for (const box of await basket.getByRole("checkbox").all()) await expect(box).toBeChecked();
  const source = basket.getByRole("region", { name: "Известная часть по выпискам" });
  const deposits = basket.getByRole("region", { name: "Полученные депозитные проценты" });
  await expect(source).toContainText("0 ₽");
  await expect(source).toContainText("2 из 2");
  await expect(deposits).toContainText("+3 ₽");
  const result = await request.get(
    "/api/returns/basket?start=2030-03-31&end=2030-04-30&categories=brokerage,iis,deposits,gold",
  );
  expect(result.headers()["cache-control"]).toBe("no-store");
  const body = await result.json();
  expect(body.result_kopecks).toBeNull();
  expect(body.rate.value).toBeNull();
  expect(body.known_partial_subtotal_kopecks).toBe("0");
  expect(body.deposit_received_interest.value_kopecks).toBe("300");
  await basket.getByText("Покрытие и причины по категориям").click();
  await expect(basket.getByText(/Текущая стоимость и прирост от цены покупки/)).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("basket-all-coverage.png"), fullPage: true });
  for (const name of ["Брокерские счета", "ИИС", "Физическое золото"])
    await basket.getByRole("checkbox", { name, exact: true }).uncheck();
  await expect(page).toHaveURL(/categories=deposits/);
  await expect(deposits).toContainText("+3 ₽");
  await page.reload();
  await expect(basket.getByRole("checkbox", { name: "ИИС", exact: true })).not.toBeChecked();
  await expect(deposits).toContainText("+3 ₽");
  await basket.getByRole("checkbox", { name: "Депозиты и накопительные", exact: true }).uncheck();
  await expect(basket).toContainText("Выбери хотя бы одну категорию");
  await expect(basket.locator("strong")).toHaveCount(0);
  await page.goBack();
  await expect(deposits).toContainText("+3 ₽");
  await page.reload();
  await expect(deposits).toContainText("+3 ₽");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
    true,
  );
});

test("duplicate alias scope fails closed without an overview request", async ({
  page,
  request,
}) => {
  const calls: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes("/api/returns/")) calls.push(r.url());
  });
  const path =
    "/v2/returns?scope=source:1234567&scope=source:7654321-000&start=2030-03-31&end=2030-04-30";
  await page.goto(path);
  await expect(
    page.getByRole("group", { name: "Счета" }).locator("button:not([disabled])"),
  ).toHaveCount(3);
  await expect(page).toHaveURL(/scope=source:1234567&scope=source:7654321-000&start=/);
  await expect(page.getByRole("region", { name: "Результат периода" })).toHaveCount(0);
  expect(calls.some((url) => url.includes("/overview"))).toBe(false);
  const bad = await request.get(
    "/api/returns/overview?scope=source:1234567&scope=source:7654321-000&start=2030-03-31&end=2030-04-30",
  );
  expect(bad.status()).toBe(422);
  // The existing app-wide HTTP error renderer drops exception headers.
  // Successful Returns reads are checked for no-store below; this regression
  // verifies invalid identity remains rejected in both UI and API.
});

test("real synthetic API → desktop: CLOSED before DRAFT, same ISIN in two accounts, exact GETs", async ({
  page,
  request,
}, testInfo) => {
  const responses: number[] = [];
  page.on("response", (r) => {
    if (r.url().includes("/api/returns/")) responses.push(r.status());
  });
  page.on("request", (r) => expect(r.method()).toBe("GET"));
  await page.goto("/v2/returns/account");
  await expect(page.getByRole("region", { name: "Результат периода" })).toContainText("+100 ₽");
  await expect(page).toHaveURL(/start=2030-03-31&end=2030-04-30/);
  await expect(
    page.getByRole("group", { name: "Счета" }).locator("button:not([disabled])"),
  ).toHaveCount(3);
  await expect(page.getByRole("group", { name: "Счета" })).not.toContainText("Учебный депозит");
  await (await accountButton(page, "source:1234567-000")).click();
  await expect(page.getByRole("region", { name: "Результат периода" })).toContainText("+100 ₽");
  await expect(page.getByRole("region", { name: "За доступные месяцы", exact: true })).toHaveCount(
    0,
  );
  const instruments = page.getByRole("region", { name: "По инструментам" });
  const tops = page.getByRole("region", { name: "Лидеры и отстающие" });
  await expect(tops.locator("li")).toHaveCount(1);
  await expect(tops.locator("li > button")).toHaveText("Учебная акция из каталога");
  await expect(instruments.getByRole("row", { name: /Учебная акция из каталога/ })).toContainText(
    "RU000A000000",
  );
  await expect(instruments.getByRole("cell", { name: /\+100/ })).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("returns-catalogue-account-a.png"),
    fullPage: true,
  });
  await (await accountButton(page, "source:7654321-000")).click();
  await expect(instruments.getByRole("cell", { name: /−100/ })).toBeVisible();
  await expect(tops.locator("li > button")).toHaveText("Учебная акция из каталога");
  await instruments
    .getByRole("table")
    .getByRole("button", { name: "Учебная акция из каталога", exact: true })
    .click();
  await expect(page.getByText("Количество: 10 → 10")).toBeVisible();
  await page.reload();
  await expect(await accountButton(page, "source:7654321-000")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(instruments.getByRole("cell", { name: /−100/ })).toBeVisible();
  const overview = await request.get(
    "/api/returns/overview?scope=source:7654321-000&start=2030-03-31&end=2030-04-30",
  );
  expect(overview.headers()["cache-control"]).toBe("no-store");
  const body = await overview.json();
  expect(body.instruments[0].pnl.value).toBe("-10000");
  expect(body.instruments[0].name).toBe("Учебная акция из каталога");
  const bad = await request.get(
    "/api/returns/overview?scope=source:7654321-000&scope=portfolio&start=2030-03-31&end=2030-04-30",
  );
  expect(bad.status()).toBe(422);
  expect(responses.every((s) => s === 200)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("returns-actual-api.png"), fullPage: true });
});

test("alias history preserves clean UNKNOWN, monthly gaps, legacy coverage and accepted compatibility", async ({
  page,
  request,
}, testInfo) => {
  const context = await (await request.get("/api/returns/context")).json();
  expect(context.scope_aliases["source:1234567"]).toBe("source:1234567-000");
  await page.goto("/v2/capital/monthly-returns?source_account=1234567#bond-slice");
  await expect(page).toHaveURL(/scope=source%3A1234567-000.*start=2030-03-31&end=2030-06-30/);
  const result = page.getByRole("region", { name: "Результат периода", exact: true });
  const history = page.getByRole("region", { name: /(?:Результат|Известная часть) по месяцам/ });
  const chart = history.getByRole("group", { name: "История результата в рублях" });
  await expect(result).toHaveCount(0);
  await expect(page.getByRole("region", { name: "За доступные месяцы", exact: true })).toHaveCount(
    0,
  );
  await expect(chart.getByRole("button")).toHaveCount(3);
  await expect(chart.getByRole("button", { name: /май.*2030/ })).toHaveAttribute("title", "—");
  await expect(chart.getByRole("button", { name: /апр.*2030/ })).toHaveAttribute(
    "title",
    "+100\u00a0₽",
  );
  await expect(chart.getByRole("button", { name: /июн.*2030/ })).toHaveAttribute(
    "title",
    "−20\u00a0₽",
  );
  await expect(history.getByRole("table")).toBeVisible();
  const gap = history
    .getByRole("row")
    .filter({ hasText: /май.*2030/ })
    .getByRole("cell")
    .first();
  await expect(gap).toContainText("—");
  await expect(gap).not.toContainText("0 ₽");
  const body = await (
    await request.get("/api/returns/overview?scope=source:1234567&start=2030-03-31&end=2030-06-30")
  ).json();
  expect(body.selected.pnl.value).toBeNull();
  expect(body.all_history.pnl.value).toBeNull();
  expect(body.all_history.rate.value).toBeNull();
  expect(body.available_months_total).toBeNull();
  // Keep exact legacy calculation oracles on their explicit basis. Its subtotal
  // must never become a clean security result or bridge the missing month.
  const legacy = await (
    await request.get(
      "/api/returns/overview?basis=legacy&scope=source:1234567&start=2030-03-31&end=2030-06-30",
    )
  ).json();
  expect(legacy.all_history.pnl.value).toBeNull();
  expect(legacy.all_history.rate.value).toBeNull();
  expect(legacy.available_months_total.pnl.value).toBe("8000");
  expect(legacy.available_months_total.covered_months).toBe(2);
  expect(legacy.available_months_total.total_months).toBe(3);
  expect(legacy.available_months_total.missing[0].period).toEqual({
    start: "2030-04-30",
    end: "2030-05-31",
  });
  const secondLegacy = await (
    await request.get(
      "/api/returns/overview?basis=legacy&scope=source:7654321-000&start=2030-03-31&end=2030-06-30",
    )
  ).json();
  expect(secondLegacy.available_months_total.pnl.value).toBe("-8000");
  await page.screenshot({
    path: testInfo.outputPath("returns-partial-coverage.png"),
    fullPage: true,
  });
  await (await accountButton(page, "source:7654321-000")).click();
  await expect(result).toHaveCount(0);
  await expect(chart.getByRole("button", { name: /апр.*2030/ })).toHaveAttribute(
    "title",
    "−100\u00a0₽",
  );
  await page.goBack();
  await expect(chart.getByRole("button", { name: /апр.*2030/ })).toHaveAttribute(
    "title",
    "+100\u00a0₽",
  );
  await page.reload();
  await expect(chart.getByRole("button", { name: /май.*2030/ })).toHaveAttribute("title", "—");
  const acceptedScope = context.accounts.find(
    (account: { label: string }) => account.label === "Учебный депозит",
  ).id;
  await page.goto(`/v2/returns?scope=${acceptedScope}&start=2030-03-31&end=2030-06-30`);
  await expect(await accountButton(page, acceptedScope)).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("combobox", { name: "Представление" })).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 1, name: "Доходность" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
    true,
  );
});
