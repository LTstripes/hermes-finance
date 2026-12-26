import { expect, test } from "@playwright/test";

test("expense coverage and goal cards share their figures with the detail and calculator", async ({
  page,
}, info) => {
  const writes: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/") && request.method() !== "GET")
      writes.push(request.method());
  });
  async function inspect(name: string) {
    for (const theme of ["dark", "light"]) {
      const toggle = page.getByRole("button", {
        name: theme === "dark" ? "Тёмная тема" : "Светлая тема",
      });
      if (await toggle.isVisible()) await toggle.click();
      await expect(page.locator("html")).toHaveCSS("color-scheme", theme);
      for (const width of [1280, 1440]) {
        await page.setViewportSize({ width, height: 900 });
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
        ).toBe(true);
        await page.screenshot({
          path: info.outputPath(`${name}-${width}-${theme}.png`),
          animations: "disabled",
        });
      }
    }
  }
  await page.goto("/v2/income?month=5");
  const coverage = page.getByRole("button", { name: /Покрытие обязательных расходов/ });
  await expect(coverage).toContainText("Не хватает 41 600 ₽/мес.");
  await expect(coverage).toContainText("За месяц 19,2% · Прогноз 22,4%");
  await coverage.press("Enter");
  const chart = page.getByRole("group", { name: "Что покрывает пассивный доход" });
  const december = chart.getByRole("button").last();
  await december.hover();
  const tip = page.getByRole("tooltip");
  await expect(tip).toContainText("За месяц · 19,2% · 9 600 ₽");
  await expect(tip).toContainText("В среднем · 16,8% · 4 из 12 мес.");
  await expect(tip).toContainText("Прогноз · 22,4%");
  await inspect("coverage");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await december.press("ArrowLeft");
  await expect(tip).toContainText("Ноябрь 2031");
  await expect(tip).toContainText("Расходы · Декабрь 2031 · 50 000 ₽");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("За месяц · 17,6%");
  await page.keyboard.press("Escape");
  const detail = page.getByRole("button", { name: "Факт и прогноз →" });
  await detail.press("Enter");
  const panel = page.getByRole("dialog");
  await expect(panel).toContainText("Жильё50 000 ₽");
  await expect(panel).toContainText("Проценты по вкладам9 600 ₽");
  await expect(panel).toContainText("Годовой прогноз по снимку от 20.12.2031");
  await page.keyboard.press("Escape");
  await expect(detail).toBeFocused();
  const history = "**/api/analytics/passive-income?*";
  await page.route(history, (route) =>
    route.fulfill({ status: 503, json: { error: { message: "Пробный сбой" } } }),
  );
  await page.reload();
  await expect(coverage).toContainText("Нет данных для среднего");
  await expect(coverage).toContainText("За месяц 19,2% · Прогноз 22,4%");
  await coverage.press("Enter");
  await december.focus();
  await expect(tip).toContainText("За месяц · 19,2% · 9 600 ₽");
  await expect(tip).toContainText("В среднем · —");
  await page.unroute(history);
  await page.reload();
  await expect(coverage).toContainText("Не хватает 41 600 ₽/мес.");
  await page.getByRole("link", { name: "Цели", exact: true }).click();
  const card = page
    .getByRole("listitem")
    .filter({ has: page.getByRole("heading", { name: "Доход от капитала" }) });
  await expect(card).toContainText("65 476 ₽/мес.");
  await expect(card).not.toContainText("Отклонение от нужного взноса");
  const trial = card.getByRole("textbox");
  await trial.fill("100000");
  await expect(card).toContainText("01.08.2032");
  await expect(card).toContainText("+34 524 ₽/мес.");
  await card.getByRole("button", { name: /План взносов/ }).press("Enter");
  await expect(
    page.getByRole("heading", { name: "План взносов · Доход от капитала" }),
  ).toBeFocused();
  await expect(page.getByLabel("Взнос в месяц")).toHaveValue("100 000");
  await page.getByLabel("Доходность в год").fill("7");
  await expect(card).toContainText("57 811 ₽/мес.");
  await page.evaluate(() => window.scrollTo(0, 0));
  await inspect("goals");
  await page.goBack();
  await expect(page).toHaveURL(/goals\?month=5$/);
  await expect(page.getByLabel("Взнос в месяц")).toHaveValue("");
  await expect(trial).toHaveValue("100 000");
  await page.route(
    "**/api/goals/2/plan?*",
    (route) => route.fulfill({ status: 503, json: { error: { message: "Пробный сбой" } } }),
    { times: 1 },
  );
  await page.reload();
  await card.getByRole("button", { name: "Повторить расчёт" }).click();
  await expect(card).toContainText("65 476 ₽/мес.");
  await expect(trial).toHaveValue("");
  await expect(card).not.toContainText("01.08.2032");
  expect(writes).toEqual([]);
  expect(errors).toEqual([]);
});

test("capital goal plan uses explicit assumptions and preserves actual progress", async ({
  page,
}, testInfo) => {
  const writes: string[] = [];
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("request", (request) => {
    if (request.url().includes("/api/") && request.method() !== "GET")
      writes.push(request.method());
    expect(request.url()).not.toContain(":8000");
  });
  await page.goto("/v2/income/goals?month=1");
  const goalCard = page
    .getByRole("listitem")
    .filter({ has: page.getByRole("heading", { name: "Капитал для проекта" }) });
  await expect(goalCard).toBeVisible();
  const card = page.getByRole("region", { name: "План взносов · Капитал для проекта" });
  const plan = card.locator("details.goal-plan");
  await expect(plan).toHaveAttribute("open", "");
  await expect(card.getByText("Прогноз даты пока недоступен")).toHaveCount(0);
  const progress = goalCard.getByRole("progressbar");
  const actual = await progress.getAttribute("value");
  await expect(
    card.getByText("Введи взнос в месяц (0 — без взносов).", { exact: true }),
  ).toBeVisible();
  const required = card.locator(".data-value").filter({ hasText: "Нужно в месяц к сроку" });
  await expect(required).toBeVisible();
  await expect(required.locator(".data-value__value")).toHaveText("45 455 ₽");
  await expect(required.getByText("Последний взнос: 45 455 ₽", { exact: true })).toBeVisible();
  await expect(card.getByLabel("Доходность в год")).toHaveValue("0");
  await expect(card.getByLabel("Первый взнос")).toHaveAttribute("placeholder", "ДД.ММ.ГГГГ");
  await card.getByLabel("Взнос в месяц").fill("0");
  await expect(card.getByText("При этих условиях цель не достигается за 100 лет.")).toBeVisible();
  await expect(required).toBeVisible();
  await expect(required.locator(".data-value__value")).toHaveText("45 455 ₽");
  await expect(required.getByText("Последний взнос: 45 455 ₽", { exact: true })).toBeVisible();
  await card.getByLabel("Взнос в месяц").fill("100 000,00");
  await card.getByLabel("Взнос в месяц").blur();
  await expect(card.getByLabel("Взнос в месяц")).toHaveValue("100 000");
  await expect(card.getByText("июнь 2032", { exact: true })).toBeVisible();
  await expect(card.getByText("+54 545 ₽ запаса", { exact: true })).toBeVisible();
  await card.getByLabel("Доходность в год").fill("15");
  const chart = card.getByRole("figure", { name: "Условная помесячная траектория капитала" });
  await expect(chart).toBeVisible();
  await expect(chart.getByText("Цель 1 500 000 ₽", { exact: true })).toBeVisible();
  await expect(chart.getByText("Ориентир", { exact: true })).toBeVisible();
  await expect(chart.getByText("Срок", { exact: true })).toBeVisible();
  await expect(chart.getByText(/Старт ·/)).toBeVisible();
  await expect(chart.getByText(/Конец ·/)).toBeVisible();
  await expect(card.getByRole("table")).not.toBeVisible();
  for (const width of [1440, 1024]) {
    await page.setViewportSize({ width, height: 900 });
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
      .toBe(true);
    await expect
      .poll(() =>
        chart
          .locator("svg")
          .first()
          .evaluate((svg) => svg.getBoundingClientRect().width > 150),
      )
      .toBe(true);
    await page.evaluate(() => {
      (document.activeElement as HTMLElement | null)?.blur();
      window.scrollTo(0, 0);
    });
    expect(
      await card.locator("input").evaluateAll((inputs) =>
        inputs.every((input) => {
          const rect = input.getBoundingClientRect();
          return (
            rect.left >= 0 &&
            rect.right <= window.innerWidth &&
            input.scrollWidth <= input.clientWidth + 1
          );
        }),
      ),
    ).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`goal-plan-${width}.png`), fullPage: true });
  }
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
    .toBe(true);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: testInfo.outputPath("goal-plan-1280-125.png"), fullPage: true });
  await plan.getByText("Подробнее", { exact: true }).click();
  await expect(card.getByRole("table")).toBeVisible();
  await card.getByLabel("Первый взнос").fill("31.02.2032");
  await expect(card.getByRole("alert")).toHaveText("Введи дату в формате ДД.ММ.ГГГГ.");
  await expect(chart).toHaveCount(0);
  await card.getByLabel("Первый взнос").fill("29.02.2032");
  await expect(chart).toBeVisible();
  await expect(progress).toHaveAttribute("value", actual ?? "");
  expect(writes).toEqual([]);
  expect(pageErrors).toEqual([]);
});

test("passive goal projects the existing capital estimate without changing actual progress", async ({
  page,
}) => {
  const writes: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/") && request.method() !== "GET")
      writes.push(request.method());
  });
  await page.goto("/v2/income/goals?month=5&goal=2");
  const passive = page.getByRole("region", { name: "План взносов · Доход от капитала" });
  const goal = page
    .getByRole("listitem")
    .filter({ has: page.getByRole("heading", { name: "Доход от капитала" }) });
  await expect(goal).toContainText("56,0%");
  await expect(goal).toContainText("4 из 12 закрытых отчётов");
  const progress = goal.getByRole("progressbar");
  const actual = await progress.getAttribute("value");
  await expect(passive).toContainText("1 785 714 ₽");
  await passive.getByLabel("Взнос в месяц").fill("100000");
  await expect(passive.getByText("август 2032", { exact: true })).toBeVisible();
  await expect(passive).toContainText("65 476 ₽");
  await passive.getByLabel("Доходность в год").fill("7");
  await expect(passive).toContainText("57 811 ₽");
  const chart = passive.getByRole("figure", { name: "Условная помесячная траектория капитала" });
  await expect(chart.getByText("Ориентир", { exact: true })).toBeVisible();
  await expect(chart.getByText("Цель 1 785 714 ₽", { exact: true })).toBeVisible();
  await expect(chart.getByText(/Конец ·/)).toContainText("1 862 150 ₽");
  await expect(progress).toHaveAttribute("value", actual ?? "");
  await page
    .getByRole("button", { name: /План взносов для цели «Капитал для проекта»/ })
    .first()
    .click();
  await expect(
    page.getByRole("region", { name: "План взносов · Капитал для проекта" }),
  ).toBeVisible();
  await expect(page).toHaveURL(/month=5&goal=1/);
  await page.reload();
  await expect(page.getByLabel("Взнос в месяц")).toHaveValue("");
  await expect(page.getByLabel("Доходность в год")).toHaveValue("0");
  await expect(progress).toHaveAttribute("value", actual ?? "");
  await page.goto("/v2/income/goals?month=3&goal=2");
  await expect(passive).toContainText("Капитал на 20.10.2031");
  await expect(passive).toContainText("История дохода по Декабрь 2031");
  await expect(passive).toContainText("В среднем есть месяцы после даты капитала.");
  expect(writes).toEqual([]);
});

test("income separates estimates, dated payments and principal across New Year and returns from the instrument", async ({
  page,
}) => {
  // One day after the fixture snapshot, the Jan 19 coupon becomes day 30.
  await page.clock.setFixedTime(new Date("2031-12-21T12:00:00Z"));
  await page.goto("/v2/income?month=5");
  const strip = page.getByRole("region", { name: "Главные показатели дохода" });
  await expect(strip.getByRole("button", { name: /Доход в месяц/ })).toContainText("159 900 ₽");
  await expect(strip).toContainText("4 из 12 мес.");
  await expect(strip).toContainText("16,8%");
  await expect(strip).toContainText("22,4%");
  const window = page.getByTestId("income-window-30");
  const boundary = window.locator('time[datetime="2032-01-19"]');
  await expect(window).toContainText("21.12.2031 — 19.01.2032 включительно");
  await expect(boundary).toBeVisible();
  await expect(window).toContainText("9 360 ₽ по датам");
  await page.getByRole("button", { name: "От даты отчёта" }).click();
  const reportDates = "20.12.2031 — 18.01.2032 включительно";
  await expect(window).toContainText(reportDates);
  await expect(boundary).toHaveCount(0);
  await expect(strip).toContainText("15 107 ₽");
  await page.getByRole("link", { name: "Все выплаты →" }).click();
  await expect(page).toHaveURL(/month=5&payoutRange=30&payoutStart=report/);
  const forecast = page.getByRole("region", { name: "Основной прогноз" });
  await expect(forecast).toContainText(reportDates);
  await expect(forecast.locator("dl").first().locator("dd")).toHaveText([
    "≈ 5 260 ₽",
    "≈ 9 847 ₽",
    "70 000 ₽",
  ]);
  const dates = forecast.getByRole("table", { name: "Выплаты за 30 дней" });
  await expect(dates).toContainText("26.12.2031");
  await expect(dates).toContainText("02.01.2032");
  await expect(dates).not.toContainText("19.01.2032");
  await expect(dates).not.toContainText("03.01.2032");
  await expect(forecast.getByRole("table", { name: "Возврат капитала за 30 дней" })).toContainText(
    "03.01.2032",
  );
  await expect(forecast).toContainText("15 107 ₽");
  await forecast.getByRole("button", { name: "12 месяцев", exact: true }).click();
  await expect(forecast.locator("dl").first().locator("dd")).toHaveText([
    "≈ 14 560 ₽",
    "≈ 120 000 ₽",
    "70 000 ₽",
  ]);
  const selector = forecast.getByLabel("Месяц выплат");
  await expect(selector.locator("option")).toHaveCount(12);
  await selector.selectOption("2032-01");
  const january = forecast.getByRole("table", { name: /Выплаты Январь/ });
  await expect(january).toContainText("19.01.2032");
  await expect(forecast.getByRole("heading", { name: "Крупнейшие плательщики" })).toBeVisible();
  await january.getByRole("link", { name: "Учебная облигация" }).first().press("Enter");
  await expect(page).toHaveURL(/\/v2\/returns\/instrument\/RU000SYNTH01/);
  await expect(page.getByText("RU000SYNTH01", { exact: false }).first()).toBeVisible();
  await page.getByRole("button", { name: /К выплатам/ }).click();
  await expect(selector).toHaveValue("2032-01");
  await page.reload();
  await expect(selector).toHaveValue("2032-01");
  await expect(january).toContainText("19.01.2032");
});
