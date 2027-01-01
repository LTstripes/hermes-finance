import { execFileSync } from "node:child_process";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "./spending-test";

const month = "2026-10";
const header =
  "operationDate transactionDate accountName accountNumber cardName cardNumber merchant amount currency status category mcc type comment bonusValue bonusTitle".split(
    " ",
  );
function bankRow(
  day: string,
  description: string,
  amount: string,
  category = "Продукты",
  direction = "Списание",
  currency = "RUR",
  transactionDate = "",
) {
  return [
    day.includes(".") ? day : `${day}.10.2026`,
    transactionDate,
    "Тестовый счёт",
    "SYNTHETIC-0001",
    "",
    "SYNTHETIC-CARD",
    description,
    amount,
    currency,
    "Выполнен",
    category,
    "",
    direction,
    "",
    "",
    "",
  ].join(",");
}
const statement = Buffer.from(
  [
    header.join(","),
    bankRow("01", "Начало месяца", "150"),
    bankRow("20", "Тестовый магазин", "500"),
    bankRow("21", "СБП Тестовый получатель", "350", "Переводы СБП"),
    bankRow("22", "Тестовый возврат", "30", "Продукты", "Пополнение"),
    bankRow("23", "Тестовая валюта", "12", "Продукты", "Списание", "EUR"),
  ].join("\n"),
);
const manual = Buffer.from(`---
finance_expenses: 1
month: ${month}
---

| Дата | Сумма | Категория | Описание | Оплата |
| --- | --- | --- | --- | --- |
| 20.10 | 500 | Продукты | Повтор из файла | альфа |
| 20.10 | 200 | Продукты | Рынок | нал |
| 20.10 | 80 | Продукты | Аптека | сбер |
`);

test("spending: mixed category types reconcile in the table, drill-down and signed history", async ({
  page,
}, info) => {
  const report = await page.request.post("/api/months", {
    data: { year: 2018, month: 10, snapshot_date: "2018-10-31" },
  });
  expect(report.ok()).toBeTruthy();
  const { id } = await report.json();
  for (const [category, expense_type, amount] of [
    ["ПРОДУКТЫ", "mandatory", "100.00"],
    ["продукты", "comfortable", "60.00"],
    ["Путешествия", "comfortable", "20.00"],
  ]) {
    const entry = await page.request.post("/api/expenses", {
      data: { reporting_month_id: id, category, amount: { amount, currency: "RUB" }, expense_type },
    });
    expect(entry.ok()).toBeTruthy();
  }
  for (const [number, refund] of [
    ["09", "30"],
    ["10", "40"],
  ]) {
    const selectedMonth = `2018-${number}`;
    const body = [
      "---",
      "finance_expenses: 1",
      `month: ${selectedMonth}`,
      "---",
      "",
      "| Дата | Сумма | Категория | Описание | Оплата |",
      "| --- | --- | --- | --- | --- |",
      `| 05.${number} | -${refund} | Продукты | Возврат | нал |`,
    ].join("\n");
    const preview = await page.request.post("/api/spending/preview", {
      multipart: {
        month: selectedMonth,
        manual: { name: "manual.md", mimeType: "text/markdown", buffer: Buffer.from(body) },
      },
    });
    expect(preview.ok()).toBeTruthy();
    const { preview_id } = await preview.json();
    expect(
      (await page.request.post(`/api/spending/preview/${preview_id}/apply`, { data: {} })).ok(),
    ).toBeTruthy();
  }

  await page.goto("/v2/spending?month=2018-10");
  const panel = page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: "Категории", exact: true }) });
  const total = panel.getByText("Итого", { exact: true }).locator("..");
  const category = panel.getByRole("button", { name: /^Продукты/ });
  await expect(category).toContainText("Разные типы");
  await expect(panel.getByRole("button", { name: /^Путешествия/ })).toContainText("Тип · Комфорт");
  await expect(category).toHaveCount(1);
  await expect(category).toContainText(/120\s*₽/);
  await expect(total).toHaveText(/140\s*₽/);

  await panel.getByRole("button", { name: "Комфорт", exact: true }).click();
  await expect(category).toContainText(/60\s*₽/);
  await expect(category).toContainText(/75,0\s*%/);
  await expect(total).toHaveText(/80\s*₽/);
  await category.click();
  const detail = panel.getByTestId("spending-category-history");
  await expect(detail.getByRole("button", { name: /Октябрь.*60/ })).toBeVisible();
  await expect(panel.getByRole("row").filter({ hasText: /60\s*₽/ })).toHaveCount(1);
  await panel.getByRole("button", { name: "Обязательные", exact: true }).click();
  await expect(category).toContainText(/100\s*₽/);
  await expect(total).toHaveText(/100\s*₽/);
  await expect(detail.getByRole("button", { name: /Октябрь.*100/ })).toBeVisible();
  await expect(panel.getByRole("row").filter({ hasText: /100\s*₽/ })).toHaveCount(1);
  await panel.getByRole("button", { name: "Прочие", exact: true }).click();
  await expect(total).toHaveText(/[-−]40\s*₽/);
  await expect(panel.getByText("Возвраты", { exact: true })).toBeVisible();
  await expect(detail.getByRole("button", { name: /Октябрь.*[-−]40/ })).toBeVisible();
  await expect(panel.getByRole("row").filter({ hasText: /Возврат.*40/ })).toHaveCount(1);

  const chart = page.getByTestId("spending-history");
  await expect(chart.getByRole("button", { name: /Сентябрь.*[-−]30/ })).toBeVisible();
  await expect(chart.getByRole("button", { name: /Октябрь.*140/ })).toBeVisible();
  await expect(chart.locator("svg text").filter({ hasText: /140\s*₽/ })).toHaveCount(1);
  const negativeBars = chart.locator('path[fill="var(--c-other)"]');
  await expect(negativeBars).toHaveCount(2);
  const zero = Number(await chart.locator(".recharts-reference-line-line").getAttribute("y1"));
  const boxes = await negativeBars.evaluateAll((paths) =>
    paths.map((path) => {
      const { y, height } = (path as SVGGraphicsElement).getBBox();
      return { y, height };
    }),
  );
  for (const { y, height } of boxes) {
    expect(y).toBeCloseTo(zero, 1);
    expect(height).toBeGreaterThan(0);
  }
  expect(boxes[1].height / boxes[0].height).toBeCloseTo(4 / 3, 2);

  await page.setViewportSize({ width: 1280, height: 800 });
  await page.route("**/api/spending/operations?*", (route) => route.fulfill({ status: 503 }), {
    times: 1,
  });
  await panel.getByRole("link", { name: "Все операции →" }).click();
  const operations = page.locator("#spending-operations");
  await operations.getByRole("button", { name: "Повторить" }).click();
  await expect(operations).toContainText(/4 операции на 140\s*₽/);
  const type = operations.getByRole("combobox", { name: "Тип расходов" });
  const destination = operations.getByRole("combobox", { name: "Категория" });
  await expect(type).toHaveValue("");
  await destination.focus();
  await destination.selectOption({ label: "Путешествия" });
  await expect(destination).toBeFocused();
  await expect(operations).toContainText(/1 операция на 20\s*₽/);
  await expect(operations.getByRole("row")).toHaveCount(2);
  await type.selectOption("mandatory");
  await expect(operations).toContainText("Операций нет");
  await page.goBack();
  await expect(type).toHaveValue("");
  await page.reload();
  await expect(destination.locator("option:checked")).toHaveText("Путешествия");
  await expect(operations).toContainText(/1 операция на 20\s*₽/);
  await operations.screenshot({ path: info.outputPath("spending-category.png") });
  await type.selectOption("comfortable");
  await destination.selectOption("");
  await expect(operations).toContainText(/2 операции на 80\s*₽/);
  await expect(total).toHaveText(/80\s*₽/);
});

test("spending: CSV and Markdown, disappearance, manual decision, saved review and charts", async ({
  page,
}) => {
  await page.goto("/v2/spending");
  const nav = page.getByRole("navigation", { name: "Основная навигация" });
  await expect(nav.getByRole("link", { name: "Расходы", exact: true })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await expect(page.getByTestId("spending-history")).toBeVisible();
  await expect(page.getByText(/Изменение итога/)).toContainText(/\+330\s*₽.*сентябрь\s+2026/);
  await expect(page.getByText(/Изменилась одна категория/)).toContainText(/Продукты \+330\s*₽/);
  await expect(page.getByRole("button", { name: /Регулярные/ })).toContainText("Неполная разметка");
  await page.getByRole("button", { name: "История категорий →", exact: true }).click();
  const trends = page.getByTestId("spending-category-trends");
  await expect(trends).toBeVisible();
  await expect(page.getByText(/Изменение итога/)).toHaveCount(0);
  await trends.getByText("Таблица по категориям", { exact: true }).click();
  await expect(trends.getByRole("table")).toBeVisible();
  await expect(trends.getByRole("checkbox").first()).toBeChecked();
  await trends.getByRole("checkbox").first().uncheck();
  await expect(trends.getByRole("checkbox").first()).not.toBeChecked();
  await page.getByRole("button", { name: "По месяцам", exact: true }).click();
  await page.getByRole("link", { name: "Загрузить расходы" }).click();

  const uploads = page.getByLabel("Выписка Альфа-Банка (CSV) или Сбера (PDF)", { exact: true });
  await uploads.setInputFiles({
    name: "fixture.xlsx",
    mimeType: "application/octet-stream",
    buffer: Buffer.from("fixture"),
  });
  await expect(page.getByRole("alert")).toContainText("Это файл Excel.");
  await expect(page.getByRole("button", { name: "Проверить" })).toBeDisabled();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Скачать шаблон ручного файла" }).click();
  expect((await download).suggestedFilename()).toBe("finance-expenses-2026-10.md");

  await uploads.setInputFiles({
    name: "Statement 01.10.2026 - 31.10.2026.csv",
    mimeType: "text/csv",
    buffer: statement,
  });
  await page
    .getByLabel("Ручной файл (.md)", { exact: true })
    .setInputFiles({ name: "expenses.md", mimeType: "text/markdown", buffer: manual });
  await page.getByRole("button", { name: "Проверить" }).click();
  await expect(page.getByRole("heading", { name: "Что изменится в октябре 2026" })).toBeVisible();
  await expect(
    page.getByText("Исчезнет 1 ранее загруженная операция", { exact: false }),
  ).toBeVisible();
  await expect(page.getByText("Старая покупка", { exact: false })).toBeVisible();
  const apply = page.getByRole("button", { name: "Применить", exact: true });
  await expect(apply).toBeDisabled();
  const duplicate = page.getByText("Пока ручная строка не входит в траты");
  await expect(duplicate).toHaveCount(1);
  await expect(page.locator('input[type="radio"]:checked')).toHaveCount(0);
  await expect(page.getByText("Тестовая валюта", { exact: false })).toBeVisible();
  const row = page
    .getByRole("radiogroup", { name: "Решение" })
    .filter({ has: page.getByRole("radio", { name: "Отдельная трата" }) })
    .locator("..");
  await row.getByRole("radio", { name: "Отдельная трата" }).click();
  await expect(page.getByText("✓ Отдельная трата")).toBeVisible();
  await expect(page.getByText("1 430 ₽", { exact: true }).first()).toBeVisible();
  const consent = page.getByRole("checkbox", {
    name: "Понимаю, эти операции будут удалены из трат",
  });
  await expect(consent).not.toBeChecked();
  await consent.check();
  await expect(apply).toBeEnabled();

  await page.getByRole("link", { name: "← К расходам" }).click();
  await expect(page.getByRole("alertdialog", { name: "Выйти без применения?" })).toBeVisible();
  await page.getByRole("button", { name: "Остаться" }).click();
  const ack = page.waitForResponse(
    (response) => response.request().method() === "POST" && response.url().endsWith("/apply"),
  );
  const read = page.waitForResponse(
    (response) =>
      response.request().method() === "GET" &&
      response.url().endsWith("/api/spending/months/2026-10"),
  );
  await apply.click();
  expect((await ack).ok()).toBe(true);
  expect((await read).ok()).toBe(true);
  await expect(page).toHaveURL(/\/v2\/spending\?month=2026-10$/);
  await expect(page.getByRole("status").filter({ hasText: /Октябрь.*обновлён/ })).toBeVisible();
  await expect(page.getByTestId("spending-history")).toBeVisible();
  await page.getByRole("button", { name: "По дням" }).click();
  await expect(page.getByTestId("spending-daily")).toBeVisible();
  await page.getByRole("button", { name: "По месяцам" }).click();
  await page.getByRole("button", { name: /полный месяц/ }).click();
  await expect(page.getByText("Альфа + ручной файл", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /Расходы в октябре/ }).click();
  await expect(page.getByText(/Среднее за .+сентябрь\s2026/).first()).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Таблица" }).click();
  await expect(page.getByRole("columnheader", { name: "Обязательные" })).toBeVisible();
  const chart = page.getByTestId("spending-history");
  const september = chart.getByRole("button", { name: /Сентябрь.*220.*альфа/i });
  await september.hover();
  await expect(chart.getByRole("tooltip")).toContainText(/Сентябрь.*Итого.*220/);
  await september.press("ArrowRight");
  await expect(chart.getByRole("tooltip")).toContainText(/Октябрь.*Итого.*1\s430/);
  await page.keyboard.press("Escape");
  await expect(chart.getByRole("tooltip")).toHaveCount(0);
  await page.keyboard.press("ArrowLeft");
  await expect(september).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/month=2026-09/);
  await page.goBack();
  await expect(page).toHaveURL(/month=2026-10/);
  const category = page.getByRole("button", { name: /^Продукты/ });
  await category.click();
  await expect(category).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByTestId("spending-category-history")).toBeVisible();
  await page.goBack();
  await expect(category).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator("#spending-operations")).toHaveCount(0);
  await page.getByRole("link", { name: "Все операции →" }).click();
  await page.getByRole("combobox", { name: "Источник", exact: true }).selectOption("cash");
  await expect(page).toHaveURL(/source=cash/);
  await expect(page.getByText(/В выборке 1 операция на/)).toBeVisible();

  await page.getByRole("link", { name: /Проверить исключения/ }).click();
  await expect(page).toHaveURL(/review=1/);
  await expect(page.getByRole("heading", { name: "Переводы" })).toBeVisible();
  const transfer = page
    .getByRole("radiogroup", { name: "Решение" })
    .filter({ has: page.getByRole("radio", { name: "Трата…" }) })
    .locator("..");
  await transfer.getByRole("radio", { name: "Не трата" }).click();
  await expect(page.getByText(/✓ Не трата · запомнится/)).toBeVisible();
  await page.getByRole("link", { name: "← К расходам" }).click();
  await page.getByRole("link", { name: "Разбор", exact: true }).click();
  await page.getByRole("link", { name: /Категории и правила/ }).click();
  await expect(page.getByRole("heading", { name: "Правила по продавцам" })).toBeInViewport();
  await page.getByRole("link", { name: "Категории", exact: true }).press("Enter");
  const categoryType = page.getByRole("combobox", { name: "Тип: Продукты" });
  await categoryType.selectOption("mandatory");
  await expect(categoryType).toHaveValue("mandatory");
  await page.getByRole("link", { name: "Правила по продавцам" }).press("Enter");
  await page.getByRole("button", { name: "Удалить", exact: true }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Удалить", exact: true }).click();
  await expect(page.getByText("Правил по продавцам пока нет")).toBeVisible();
});

test("annual payment note persists, projects a monthly amount and can stop renewing", async ({
  page,
}) => {
  await page.goto("/v2/spending?month=2026-09");
  await page.getByRole("link", { name: "Все операции →" }).click();
  const purchase = page.getByRole("button", { name: "Сентябрьская покупка", exact: true });
  await purchase.focus();
  await page.keyboard.press("Enter");
  const card = page.getByRole("dialog", { name: "Карточка покупки" });
  await card.getByLabel("Моя заметка").fill("Проезд на работу");
  await page.keyboard.press("Escape");
  const discard = page.getByRole("alertdialog", { name: "Закрыть без сохранения?" });
  await expect(discard).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(discard).toHaveCount(0);
  await expect(card.getByLabel("Моя заметка")).toHaveValue("Проезд на работу");
  await card.getByLabel("Обязательность для бюджета").selectOption("true");
  await card.getByLabel("Планирую повторять").check();
  await card.getByLabel("Интервал, месяцев").fill("12");
  await card.getByLabel("Следующая оплата").fill("2027-09-01");
  await card.getByLabel("Ожидаемая сумма, ₽").fill("24000,00");
  await card.getByRole("button", { name: "Сохранить" }).click();
  await expect(card.getByRole("status")).toHaveText("Сохранено");
  await expect(card.getByText(/В среднем за месяц/)).toContainText("2 000");
  await card.getByRole("button", { name: "Закрыть", exact: true }).click();
  await page.reload();
  await purchase.click();
  await expect(card.getByLabel("Моя заметка")).toHaveValue("Проезд на работу");
  await expect(card.getByLabel("Следующая оплата")).toHaveValue("2027-09-01");
  await card.getByLabel("Планирую повторять").uncheck();
  await card.getByRole("button", { name: "Сохранить" }).click();
  await expect(card.getByRole("status")).toHaveText("Сохранено");
  await expect(card.getByLabel("Моя заметка")).toHaveValue("Проезд на работу");
  await expect(card.getByLabel("Следующая оплата")).toHaveCount(0);
});

test("record next rent against the existing schedule and undo the selection", async ({
  page,
  request,
}) => {
  async function rent(month: number) {
    const report = await request.post("/api/months", {
      data: { year: 2024, month, snapshot_date: `2024-${month}-28` },
    });
    expect(report.ok()).toBe(true);
    const fact = await request.post("/api/expenses", {
      data: {
        reporting_month_id: (await report.json()).id,
        category: "Аренда жилья",
        expense_type: "mandatory",
        amount: { amount: "30000.00", currency: "RUB" },
      },
    });
    expect(fact.ok()).toBe(true);
  }
  await rent(10);
  await rent(11);
  async function open(month: string) {
    await page.goto(`/v2/spending?month=${month}#spending-operations`);
    await page.getByRole("button", { name: "Аренда жилья", exact: true }).click();
    return page.getByRole("dialog", { name: "Карточка покупки" });
  }
  const first = await open("2024-10");
  await first.getByLabel("Планирую повторять").check();
  await first.getByLabel("Интервал, месяцев").fill("1");
  await first.getByRole("button", { name: "Сохранить" }).click();
  await expect(first.getByRole("status")).toHaveText("Сохранено");
  await first.getByRole("button", { name: "Закрыть", exact: true }).click();
  const second = await open("2024-11");
  const pick = second.getByLabel("Существующий график");
  const schedule = pick.getByRole("option", { name: /Аренда жилья · Октябрь\s2024/ });
  await expect(schedule).toHaveCount(1);
  const scheduleId = await schedule.getAttribute("value");
  if (!scheduleId) throw new Error("Не найден график октябрьской аренды");
  await pick.selectOption(scheduleId);
  await second.getByRole("button", { name: "Уже оплачено по этому графику" }).click();
  await expect(second.getByText(/Оплачено по графику · Аренда жилья/)).toBeVisible();
  await second.getByRole("button", { name: "Закрыть", exact: true }).click();
  await open("2024-11");
  await second.getByRole("button", { name: "Отменить решение" }).click();
  await expect(second.getByText(/Оплачено по графику · Аренда жилья/)).toHaveCount(0);
});

test("report expenses open in the same month before its first upload", async ({
  page,
  request,
}) => {
  const report = await request.post("/api/months", {
    data: { year: 2025, month: 12, snapshot_date: "2026-01-02" },
  });
  expect(report.ok()).toBe(true);
  const { id } = await report.json();
  const expense = await request.post("/api/expenses", {
    data: {
      reporting_month_id: id,
      category: "Тестовый проездной",
      expense_type: "mandatory",
      amount: { amount: "24000.00", currency: "RUB" },
    },
  });
  expect(expense.ok()).toBe(true);
  const source = `/v2/close?month=${id}&panel=budget`;
  await page.goto(source);
  const details = page.getByRole("button", { name: "Записи отчёта и план по категориям" });
  await expect(details).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByRole("link", { name: "Загрузить выписку или Markdown" })).toHaveAttribute(
    "href",
    "/v2/spending/import?month=2025-12",
  );
  await details.click();
  await expect(
    page
      .getByRole("table", { name: "Расходы месяца" })
      .getByRole("cell", { name: "Тестовый проездной" }),
  ).toBeVisible();
  await details.click();
  await page.getByRole("link", { name: "Открыть ленту расходов" }).click();
  await expect(page).toHaveURL(/month=2025-12#spending-operations$/);
  await expect(page.getByRole("heading", { name: "Записи из отчёта месяца" })).toBeVisible();
  await expect(page.locator("#spending-operations")).toContainText(
    "Пока видны только записи отчёта за выбранный месяц. Выписка и ручной файл не загружены.",
  );
  await expect(page.getByText("Расходы за декабрь", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("row").filter({ hasText: "Тестовый проездной" })).toContainText(
    "24 000",
  );
  await page.goBack();
  await expect(page.getByRole("link", { name: "Открыть ленту расходов" })).toBeVisible();
});

test("recovers a committed import after the apply response is lost using only GET", async ({
  page,
}) => {
  const period = "2023-01";
  const source = `---
finance_expenses: 1
month: ${period}
---

| Дата | Сумма | Категория | Описание | Оплата |
| --- | --- | --- | --- | --- |
| 10.01 | 120 | Продукты | Магазин | нал |
`;
  await page.goto(`/v2/spending/import?month=${period}`);
  await page.getByLabel("Ручной файл (.md)", { exact: true }).setInputFiles({
    name: "expenses.md",
    mimeType: "text/markdown",
    buffer: Buffer.from(source),
  });
  await page.getByRole("button", { name: "Проверить", exact: true }).click();
  let applications = 0;
  await page.route("**/api/spending/preview/*/apply", async (route) => {
    applications++;
    const committed = await route.fetch();
    expect(committed.ok()).toBe(true);
    await route.abort();
  });
  await page.getByRole("button", { name: "Применить", exact: true }).click();
  const read = page.waitForResponse(
    (response) =>
      response.request().method() === "GET" &&
      /\/api\/spending\/preview\/[^/]+\/result$/.test(response.url()),
  );
  await page.getByRole("button", { name: "Проверить сохранение ещё раз" }).click();
  expect((await read).ok()).toBe(true);
  await expect(page).toHaveURL(/\/v2\/spending\?month=2023-01$/);
  await expect(page.getByRole("status").filter({ hasText: /обновлён/ })).toBeVisible();
  expect(applications).toBe(1);
});

test("history: successive statements use fresh previews and a local decision preserves earlier spending", async ({
  page,
  request,
}) => {
  const statementFor = (name: string, ...rows: string[]) => ({
    name,
    mimeType: "text/csv",
    buffer: Buffer.from([header.join(","), ...rows].join("\n")),
  });
  const merchant = "Синтетический продавец";
  const february = statementFor(
    "Statement 01.02.2024 - 29.02.2024.csv",
    bankRow("29.02.2024", merchant, "500", "Продукты", "Списание", "RUR", "01.03.2024"),
  );
  const april = statementFor(
    "Statement 01.04.2024 - 30.04.2024.csv",
    bankRow("10.04.2024", merchant, "30", "Продукты", "Пополнение"),
    bankRow("12.04.2024", "Другой магазин", "80"),
  );
  const saved = async (month: string) => {
    const response = await request.get(`/api/spending/months/${month}`);
    expect(response.ok()).toBe(true);
    return response.json();
  };
  await page.goto("/v2/spending/import?month=2024-04");
  const requests: string[] = [];
  page.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (path === "/api/spending/preview") requests.push("preview");
    if (/^\/api\/spending\/preview\/[^/]+\/apply$/.test(path)) requests.push("apply");
    if (/^\/api\/spending\/preview\/[^/]+\/result$/.test(path)) requests.push("verify");
  });
  await page
    .getByLabel("Выбрать несколько выписок", { exact: true })
    .setInputFiles([april, february]);
  const apply = page.getByRole("button", { name: "Применить", exact: true });
  await expect(page.getByRole("heading", { name: /Что изменится в феврале 2024/ })).toBeVisible();
  expect((await saved("2024-02")).loaded).toBe(false);
  expect(requests).toEqual(["preview"]);
  await page.route(
    "**/api/spending/preview/*/apply",
    async (route) => {
      const response = await route.fetch();
      expect(response.ok()).toBe(true);
      await route.abort();
    },
    { times: 1 },
  );
  await apply.click();
  await page.getByRole("button", { name: "Проверить сохранение ещё раз" }).click();
  await expect(page.getByRole("heading", { name: /Что изменится в апреле 2024/ })).toBeVisible();
  expect(requests).toEqual(["preview", "apply", "verify", "preview"]);
  await page.route(
    "**/api/spending/preview/*/decisions",
    async (route) => {
      expect((await route.fetch()).ok()).toBe(true);
      await route.abort();
    },
    { times: 1 },
  );
  await page.getByRole("radio", { name: "Не трата", exact: true }).click();
  const recheck = page.getByRole("button", { name: "Проверить заново", exact: true });
  await expect(recheck).toBeVisible();
  await expect(apply).toBeDisabled();
  await recheck.click();
  await expect(apply).toBeEnabled();
  await page.getByRole("radio", { name: "Не трата", exact: true }).click();
  await expect(page.getByText("✓ Не трата")).toBeVisible();
  await apply.click();
  await page.getByRole("link", { name: "Открыть расходы", exact: true }).click();
  await expect(page).toHaveURL(/\/v2\/spending\?month=2024-04$/);
  await page.reload();
  await expect(page.getByTestId("spending-history")).toBeVisible();
  expect(requests).toEqual(["preview", "apply", "verify", "preview", "preview", "apply"]);
  const statementOnly = {
    loaded: true,
    has_statement: true,
    has_manual: false,
    coverage: { full: true },
  };
  expect(await saved("2024-02")).toMatchObject({ ...statementOnly, total: { amount: "500.00" } });
  expect(await saved("2024-03")).toMatchObject({ loaded: false, total: null });
  expect(await saved("2024-04")).toMatchObject({ ...statementOnly, total: { amount: "80.00" } });
});

test("history: resolve a possible duplicate from a retained manual file after saving", async ({
  page,
  request,
}) => {
  const path = "/v2/spending/import?month=2023-10";
  await page.goto(path);
  await page.getByLabel("Ручной файл (.md)", { exact: true }).setInputFiles({
    name: "expenses.md",
    mimeType: "text/markdown",
    buffer: Buffer.from(manual.toString().replace("2026-10", "2023-10")),
  });
  await page.getByRole("button", { name: "Проверить", exact: true }).click();
  const apply = page.getByRole("button", { name: "Применить", exact: true });
  await apply.click();
  await expect(page).toHaveURL(/spending\?month=2023-10$/);
  await page.goto(path);
  await page.getByLabel("Выбрать несколько выписок", { exact: true }).setInputFiles({
    name: "Statement 01.10.2023 - 31.10.2023.csv",
    mimeType: "text/csv",
    buffer: Buffer.from([header.join(","), bankRow("20.10.2023", "Магазин", "500")].join("\n")),
  });
  const separate = page.getByRole("radio", { name: "Отдельная трата" });
  await expect(page.getByText(/Разбери её после сохранения месяца/)).toBeVisible();
  await expect(separate).toHaveCount(0);
  await apply.click();
  await page.getByRole("link", { name: "Разобрать (1)" }).click();
  await separate.click();
  await expect(page.getByText("✓ Отдельная трата")).toBeVisible();
  const saved = await request.get("/api/spending/months/2023-10");
  expect(await saved.json()).toMatchObject({
    has_statement: true,
    has_manual: true,
    open_exceptions: { count: 0 },
    total: { amount: "1280.00" },
  });
});

test("diary spending explains the residual without changing the closed report", async ({
  page,
}) => {
  async function create(path: string, data: object) {
    const response = await page.request.post(`/api/${path}`, { data });
    expect(response.status(), await response.text()).toBe(201);
    return response.json();
  }
  const account = await create("accounts", { name: "Тестовые наличные", account_type: "cash" });
  for (const m of [1, 2]) {
    const report = await create("months", {
      year: 2022,
      month: m,
      snapshot_date: m === 1 ? "2022-01-31" : "2022-02-28",
    });
    await create("cash-balances", {
      reporting_month_id: report.id,
      account_id: account.id,
      name: "Кошелёк",
      amount: { amount: m === 1 ? "1000.00" : "500.00", currency: "RUB" },
    });
    expect((await page.request.post(`/api/months/${report.id}/close`)).status()).toBe(200);
  }
  await page.goto("/v2/spending/import?month=2022-02");
  const capital = page.getByRole("link", { name: "Портфель", exact: true });
  const residual = page.getByTestId("capital-unexplained");
  const diary = page.getByRole("link", { name: "Открыть расходы за месяц" });
  async function checkReport() {
    if (!page.url().includes("#capital-change-title"))
      await page.getByRole("link", { name: "Изменение", exact: true }).click();
    await expect(residual).toContainText("−500 ₽");
  }
  await capital.click();
  await checkReport();
  await expect(diary).toHaveCount(0);
  await page.goBack();
  await page.goBack();
  await page.getByLabel("Ручной файл (.md)", { exact: true }).setInputFiles({
    name: "expenses.md",
    mimeType: "text/markdown",
    buffer: Buffer.from(`---
finance_expenses: 1
month: 2022-02
---

| Дата | Сумма | Категория | Описание | Оплата |
| --- | --- | --- | --- | --- |
| 10.02 | 125,50 | Продукты | Рынок | нал |
`),
  });
  await page.getByRole("button", { name: "Проверить", exact: true }).click();
  await page.getByRole("button", { name: "Применить", exact: true }).click();
  await expect(page).toHaveURL(/\/v2\/spending\?month=2022-02$/);
  await capital.click();
  await checkReport();
  await expect(residual).toHaveAccessibleDescription(/С дневником остаток составил бы −374,50\s₽/);
  await diary.press("Enter");
  await expect(page).toHaveURL(/\/v2\/spending\?month=2022-02$/);
  await page.goBack();
  await expect(page).toHaveURL(/\/v2\/capital#capital-change-title$/);
  await page.setViewportSize({ width: 1024, height: 682 });
  await page.reload();
  await checkReport();
  await expect(diary).toBeVisible();
  await expect(residual).toHaveAccessibleDescription(/С дневником остаток составил бы −374,50\s₽/);
});

test("diary analysis keeps accepted amounts and previews safe labels", async ({ page }) => {
  test.setTimeout(75_000);
  await page.setViewportSize({ width: 1280, height: 820 });
  const api = page.request;
  const report = await api.post("/api/months", {
    data: { year: 2019, month: 10, snapshot_date: "2019-10-31" },
  });
  expect(report.ok()).toBe(true);
  const { id } = await report.json();
  const entry = await api.post("/api/expenses", {
    data: {
      reporting_month_id: id,
      category: "Жильё",
      expense_type: "mandatory",
      is_recurring: true,
      amount: { amount: "500.00", currency: "RUB" },
    },
  });
  expect(entry.ok()).toBe(true);
  const selected = "2019-10";
  const preview = await api.post("/api/spending/preview", {
    multipart: {
      month: selected,
      statement: {
        name: "Statement 01.10.2019 - 31.10.2019.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          [
            header.join(","),
            bankRow("03.10.2019", "Учебная покупка", "500"),
            bankRow("04.10.2019", "Учебная покупка", "31000.53"),
          ].join("\n"),
        ),
      },
    },
  });
  const applied = await api.post(
    `/api/spending/preview/${(await preview.json()).preview_id}/apply`,
    { data: {} },
  );
  expect(applied.ok()).toBe(true);
  const operations: { id: number }[] = (await applied.json()).month.operations;
  const link = await api.post("/api/spending/links", {
    data: {
      expense_entry_id: (await entry.json()).id,
      operation_ids: operations.map((op) => op.id),
    },
  });
  expect(link.ok()).toBe(true);
  const before = await (await api.get(`/api/spending/close/${id}`)).json();
  expect(
    (
      await api.post(`/api/spending/close/${id}`, { data: { basis: "diary", token: before.token } })
    ).ok(),
  ).toBe(true);
  const path = `/v2/spending/analysis?month=${selected}`;
  await page.goto(path);
  const queue = page.getByRole("button", { name: /Крупные и неразобранные/ });
  await queue.click();
  const large = page.getByRole("button", { name: "Разобрать операцию 2" });
  await large.focus();
  await large.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Настройки разбора" });
  await expect(dialog).toContainText(/разница 31\s000,53/);
  await dialog.getByLabel("Запись отчёта «Жильё»").selectOption("false");
  await dialog.getByLabel("Категория для разбора").fill("Личная покупка");
  await dialog.getByLabel("Тип для разбора").selectOption("comfortable");
  await dialog.getByLabel("Регулярность").selectOption("one_off");
  await dialog.getByLabel("Событие").fill("Тестовая поездка");
  await page.route(
    "**/api/spending/analysis/2019-10",
    async (route) => {
      if (route.request().method() === "PUT") await route.continue();
      else await route.abort();
    },
    { times: 2 },
  );
  await dialog.getByRole("button", { name: "Сохранить" }).click();
  await expect(dialog.getByRole("alert")).toContainText("не удалось проверить результат");
  await dialog.getByRole("button", { name: "Проверить сохранение" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(large).toBeFocused();
  await page.reload();
  await expect(page.locator("#analysis-lines")).toContainText("Самостоятельная покупка");
  await expect(page.locator("#analysis-lines")).toContainText("Тестовая поездка");
  const labels = page.locator("#diary-export-labels");
  await labels.locator("summary").click();
  const privateCategory = labels.getByRole("row").filter({ hasText: "Личная покупка" });
  await privateCategory.getByRole("button", { name: "Выбрать название" }).click();
  await dialog.getByLabel("Безопасное название").selectOption("Спорт");
  await dialog.getByRole("button", { name: "Показать изменения" }).click();
  await expect(dialog).toContainText("Личная покупка → Спорт");
  await dialog.getByRole("button", { name: "Сохранить" }).click();
  await expect(privateCategory).toContainText("Спорт");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole("link", { name: "К операциям" }).click();
  await page.goBack();
  await expect(page).toHaveURL(/analysis\?month=2019-10/);
  await expect(page.locator("#analysis-lines")).toContainText("Личная покупка");
  const after = await (await api.get(`/api/spending/close/${id}`)).json();
  expect(after).toMatchObject({
    basis: "diary",
    changed: false,
    report_kopecks: 3150053,
    diary_kopecks: 3150053,
  });
});

test("Sber PDF to a reviewed draft, then download both reports", async ({ page }) => {
  test.setTimeout(90_000);
  page.setDefaultTimeout(9500);
  const api = page.request;
  const created = await api.post("/api/months", {
    data: { year: 2025, month: 10, snapshot_date: "2025-10-31" },
  });
  expect(created.status(), await created.text()).toBe(201);
  const { id } = await created.json();
  const money = (amount: string) => ({ amount, currency: "RUB" });
  const income = await api.post("/api/incomes", {
    data: {
      reporting_month_id: id,
      income_type: "salary",
      name: "Выплаты",
      gross_amount: money("1100.00"),
      tax_amount: money("100.00"),
      net_amount: money("900.00"),
    },
  });
  expect(income.status(), await income.text()).toBe(201);
  const backend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../backend");
  const python =
    process.env.HERMES_E2E_PYTHON ??
    (process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python");
  const buffer = execFileSync(
    path.resolve(backend, python),
    [
      "-I",
      "-B",
      "-X",
      "utf8",
      "-c",
      "import sys; sys.path.insert(0, 'tests'); from _sber_pdf import sber_pdf; sys.stdout.buffer.write(sber_pdf(previous_month=True,changes=[('2030','2025'),('Перевод с карты','Покупка'),('Перевод для Теста','Второй магазин')]))",
    ],
    { cwd: backend },
  );
  await page.setViewportSize({ width: 1280, height: 820 });
  const layout = async () =>
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
  await page.goto("/v2/spending/import?month=2025-10");
  await expect(page.getByText(/Из выписки за несколько месяцев/)).toBeVisible();
  const input = page.getByLabel("Выписка Альфа-Банка (CSV) или Сбера (PDF)", { exact: true });
  const submit = page.getByRole("button", { name: "Проверить", exact: true });
  const file = { name: "test.pdf", mimeType: "application/pdf", buffer };
  await input.setInputFiles({ ...file, buffer: Buffer.from("%PDF-broken") });
  await submit.click();
  await expect(page.getByText(/Не удалось прочитать выписку Сбера/).first()).toBeVisible();
  await input.setInputFiles(file);
  await submit.click();
  const apply = page.getByRole("button", { name: "Применить", exact: true });
  await expect(apply).toBeEnabled();
  await expect(page.getByText(/Отпускные/).first()).toBeVisible();
  await layout();
  await apply.focus();
  await expect(apply).toBeFocused();
  await apply.press("Enter");
  await expect(page).toHaveURL(/spending\?month=2025-10$/);
  await page.reload();
  await expect(page.getByTestId("spending-history")).toBeVisible();
  expect((await (await api.get("/api/spending/months/2025-10")).json()).total.amount).toBe("75.40");
  const payroll = await api.get(`/api/incomes/sber/${id}`);
  expect(await payroll.json()).toEqual([
    { kind: "vacation", day: "2025-10-10", net_amount: money("1000.00") },
  ]);
  await page.goto(`/v2/close?month=${id}&panel=income`);
  await page.getByRole("checkbox", { name: "Отпускные" }).check();
  const saved = page.waitForResponse(
    (r) => r.request().method() === "PATCH" && r.url().includes("/api/incomes/"),
  );
  await page.getByRole("button", { name: /Заменить и сохранить/ }).click();
  expect((await (await saved).json()).net_amount.amount).toBe("1000.00");
  await expect(page.getByText("Совпадает", { exact: true })).toBeVisible();
  await layout();
  await page.goto(`/v2/close?month=${id}&panel=close#diary-close`);
  await page.getByRole("button", { name: "Принять расходы из дневника" }).click();
  const manual = page.getByRole("button", { name: "Вернуть ручной расчёт" });
  await expect(manual).toBeEnabled();
  await page.reload();
  await expect(manual).toBeEnabled();
  await layout();
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/v2/data/files");
  await page.route("**/api/export/ai-reviews/zip?mode=overview*", (route) => route.abort(), {
    times: 1,
  });
  const overview = page.getByRole("button", { name: "Ежемесячный анализ", exact: true });
  await overview.focus();
  await expect(overview).toBeFocused();
  await overview.press("Enter");
  await expect(page.getByRole("alert").first()).toBeVisible();
  await expect(overview).toBeEnabled();
  await layout();
  await page.reload();
  await page.setViewportSize({ width: 1280, height: 820 });
  for (const [name, mode] of [
    ["Ежемесячный анализ", "overview"],
    ["Подробная сверка", "full"],
  ]) {
    const button = page.getByRole("button", { name, exact: true });
    await expect(button).toBeEnabled();
    await layout();
    const pending = page.waitForEvent("download");
    await button.click();
    const download = await pending;
    expect(download.suggestedFilename()).toMatch(
      new RegExp(`^hermes-ai-reviews-${mode}-.*\\.zip$`),
    );
    expect((await readFile(await download.path())).subarray(0, 2).toString()).toBe("PK");
  }
  await page.goBack();
  await expect(manual).toBeEnabled();
});

test("category review, grouped cadence and undo preserve a closed diary and recover lost reads", async ({
  page,
}) => {
  const api = page.request;
  const month = "2020-04";
  const report = await api.post("/api/months", {
    data: { year: 2020, month: 4, snapshot_date: "2020-04-30" },
  });
  expect(report.ok()).toBe(true);
  const { id } = await report.json();
  const preview = await api.post("/api/spending/preview", {
    multipart: {
      month,
      statement: {
        name: "Statement 01.04.2020 - 30.04.2020.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          [
            header.join(","),
            bankRow("03.04.2020", "Учебная покупка А", "100.25", "Тестовая еда"),
            bankRow("04.04.2020", "Учебная покупка Б", "200.25", "Тестовая еда"),
            bankRow("05.04.2020", "Учебный билет", "300.50", "Тестовый транспорт"),
          ].join("\n"),
        ),
      },
    },
  });
  expect(preview.ok()).toBe(true);
  const applied = await api.post(
    `/api/spending/preview/${(await preview.json()).preview_id}/apply`,
    { data: {} },
  );
  expect(applied.ok()).toBe(true);
  const analysis = `/api/spending/analysis/${month}`;
  const state = async () => (await (await api.get(analysis)).json()).editor;
  const close = async () => (await api.get(`/api/spending/close/${id}`)).json();
  await page.goto(`/v2/spending?month=${month}`);
  await page.getByRole("button", { name: /^Тестовая еда/ }).click();
  const editCategory = page.getByRole("link", { name: "Изменить категорию" });
  await editCategory.press("Enter");
  await expect(page).toHaveURL(/data\/rules\?month=2020-04#category-\d+$/);
  await expect(page.getByRole("row", { name: /^Тестовая еда/ })).toBeFocused();
  await page.goBack();
  await expect(editCategory).toBeFocused();
  await expect(editCategory).toBeInViewport();
  await page.getByRole("link", { name: /Разобрать покупки категории/ }).click();
  const search = page.getByLabel("Поиск операций");
  const checkboxes = page.getByRole("checkbox", { name: /Отметить покупку/ });
  await expect(checkboxes).toHaveCount(2);
  await search.fill("покупка");
  const settings = page.getByRole("link", { name: /Категории и правила/ });
  await settings.focus();
  await settings.evaluate((item) => item.scrollIntoView({ block: "start" }));
  const top = await page.evaluate(() => window.scrollY);
  expect(top).toBeGreaterThan(0);
  await settings.press("Enter");
  await expect(page).toHaveURL(/data\/rules\?month=2020-04&rules=merchants$/);
  await expect(
    page
      .getByRole("navigation", { name: "Основная навигация" })
      .getByRole("link", { name: "Настройки" }),
  ).toHaveAttribute("aria-current", "page");
  await page.getByRole("link", { name: "Связи с месяцем" }).press("Enter");
  await page.reload();
  await page.getByRole("link", { name: /К разбору/ }).click();
  await expect(search).toHaveValue("покупка");
  await expect(settings).toBeFocused();
  await expect(settings).toBeInViewport();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(top);
  await settings.press("Enter");
  await expect(page.getByRole("heading", { name: "Правила по продавцам" })).toBeVisible();
  await page.goBack();
  await expect(search).toHaveValue("покупка");
  await expect(settings).toBeFocused();
  await settings.press("Enter");
  await page.getByRole("link", { name: "Категории", exact: true }).press("Enter");
  await page.getByRole("button", { name: "Действия с категорией «Тестовая еда»" }).click();
  await page.getByRole("menuitem", { name: "Переименовать" }).click();
  await page.getByLabel("Название категории").fill("Черновое название");
  await page.getByRole("link", { name: /К разбору/ }).click();
  await page.getByRole("button", { name: "Перейти без сохранения" }).click();
  await expect(search).toHaveValue("покупка");
  await expect(settings).toBeFocused();
  await expect(checkboxes).toHaveCount(2);
  await page.getByRole("link", { name: "Загрузить расходы" }).click();
  await page.getByRole("link", { name: /К разбору/ }).click();
  await expect(search).toHaveValue("покупка");
  await search.clear();
  await expect(checkboxes).toHaveCount(2);
  for (const closed of [false, true]) {
    if (closed) {
      const account = await api.post("/api/accounts", {
        data: { name: "Тестовая касса", account_type: "cash" },
      });
      const balance = await api.post("/api/cash-balances", {
        data: {
          reporting_month_id: id,
          account_id: (await account.json()).id,
          name: "Кошелёк",
          amount: { amount: "2000.00", currency: "RUB" },
        },
      });
      expect(balance.ok()).toBe(true);
      const receipt = await close();
      const accepted = await api.post(`/api/spending/close/${id}`, {
        data: { basis: "diary", token: receipt.token },
      });
      expect(accepted.ok()).toBe(true);
      expect((await api.post(`/api/months/${id}/close`)).ok()).toBe(true);
      await page.reload();
      await expect(checkboxes).toHaveCount(2);
      await expect(page.locator("summary").filter({ hasText: "Сверка месяца" })).toContainText(
        "Расходы в дневнике и отчёте совпадают",
      );
    }
    const before = await state();
    const reportState = await close();
    for (const item of await checkboxes.all()) {
      await item.focus();
      await item.press("Space");
    }
    await page.getByRole("button", { name: /Разметить выбранные · 2 на 300,5/ }).click();
    const dialog = page.getByRole("dialog", { name: "Регулярность покупок" });
    await expect(dialog).toContainText(/Выбрано 2 на 300,5/);
    await dialog.getByLabel("Регулярность для выбранных").selectOption("regular");
    await dialog.getByRole("button", { name: "Подтвердить пометки" }).click();
    const undo = page.getByRole("button", { name: "Отменить последнюю разметку" });
    await expect(undo).toBeVisible();
    await expect(page.getByText(/Разобрано 50,0%/)).toBeVisible();
    const after = await state();
    expect(after.coverage).toMatchObject({ remaining_count: 1, remaining: "300.50" });
    expect(
      after.rows.filter(
        (row: { edit: { cadence: string | null } }) => row.edit.cadence === "regular",
      ),
    ).toHaveLength(2);
    expect(await close()).toEqual(reportState);
    await undo.click();
    const confirm = page.getByRole("dialog", { name: "Отмена последней разметки" });
    const writes: string[] = [];
    const pattern = `**${analysis}`;
    let lost = false;
    await page.route(pattern, async (route) => {
      if (route.request().method() === "PUT") writes.push(route.request().postDataJSON().kind);
      if (!closed && route.request().method() === "GET" && writes.length === 1 && !lost) {
        lost = true;
        return route.abort();
      }
      return route.continue();
    });
    await confirm.getByRole("button", { name: "Подтвердить отмену" }).click();
    if (!closed) {
      await expect(confirm.getByRole("alert")).toContainText(
        "Не удалось проверить результат отмены",
      );
      await confirm.getByRole("button", { name: "Проверить результат" }).click();
    }
    await expect(confirm).toHaveCount(0);
    await expect(page.getByText("Последняя разметка отменена")).toBeVisible();
    await page.unroute(pattern);
    expect(writes).toEqual(["undo_cadence"]);
    expect(await state()).toEqual(before);
    expect(await close()).toEqual(reportState);
    await expect(undo).toHaveCount(0);
  }
});

test("spending: a refund changes review progress independently of net expenses", async ({
  page,
}) => {
  const selected = "2017-10";
  const buffer = Buffer.from(`---
finance_expenses: 1
month: ${selected}
---

| Дата | Сумма | Категория | Описание | Оплата |
| --- | --- | --- | --- | --- |
| 01.10 | 1000 | Книги | Заказ | нал |
| 02.10 | -100 | Книги | Возврат | нал |
`);
  const preview = await page.request.post("/api/spending/preview", {
    multipart: {
      month: selected,
      manual: { name: "manual.md", mimeType: "text/markdown", buffer },
    },
  });
  expect(preview.ok()).toBeTruthy();
  const { preview_id } = await preview.json();
  const apply = await page.request.post(`/api/spending/preview/${preview_id}/apply`, { data: {} });
  expect(apply.ok()).toBeTruthy();

  await page.goto(`/v2/spending?month=${selected}`);
  const review = page.getByRole("link", { name: /Разобрано 0,0%/ });
  await expect(review).toContainText("Не разобрано · 1 100 ₽ · 2 операции");
  const actual = page.getByRole("button", { name: /Расходы в октябре/ });
  await expect(actual).toContainText("900 ₽");
  await expect(actual).toContainText("Известная часть");
  await expect(page.getByText(/Изменение итога/)).toHaveCount(0);
  await actual.press("Enter");
  await expect(page.getByRole("link", { name: /Все известные расходы/ })).toContainText("900 ₽");
  await page.keyboard.press("Escape");
  await expect(actual).toBeFocused();
  await review.press("Enter");
  const unknown = page.getByRole("button", { name: /Не разобрано/ });
  const all = page.getByRole("button", { name: /Все расходы/ });
  await expect(unknown).toBeFocused();
  await expect(unknown).toHaveAttribute("aria-pressed", "true");
  await expect(unknown).toContainText("1 100 ₽ · 2 операции");
  await expect(all).toContainText("900 ₽");
  await expect(page.getByText(/В выборке/)).toContainText("расходы 900 ₽ · к разбору 1 100 ₽");

  const dialog = page.getByRole("dialog", { name: "Настройки разбора" });
  const save = dialog.getByRole("button", { name: "Сохранить" });
  await page.getByRole("button", { name: "Разобрать операцию 1" }).click();
  await dialog.getByLabel("Регулярность").selectOption("regular");
  await save.click();
  await expect(page.getByText(/Разобрано 90,9%/)).toContainText("1 000 ₽ из 1 100 ₽");
  await expect(unknown).toContainText("100 ₽ · 1 операция");
  await expect(page.getByRole("button", { name: /Разобрать операцию/ })).toHaveCount(1);
  await page.getByRole("button", { name: "Разобрать операцию 2" }).click();
  await dialog.getByLabel("Вернули за покупку").selectOption(`${selected}:e1`);
  await save.click();
  await expect(page.getByText(/Разобрано 100,0%/)).toContainText("900 ₽ из 900 ₽");
  await expect(unknown).toContainText("0 ₽ · 0 операций");
  await expect(page.getByText("Таких операций в выборке нет.")).toBeVisible();
  await all.click();
  await expect(page).not.toHaveURL(/bucket=unknown/);
  await page.reload();
  await expect(all).toHaveAttribute("aria-pressed", "true");
  await expect(all).toContainText("900 ₽");
  await expect(page.getByRole("button", { name: /Разобрать операцию/ })).toHaveCount(2);
});

test("spending: zero and sub-kopeck averages keep the sample and ruble changes", async ({
  page,
}) => {
  // Net expenses in RUB: 0, 0, 0, 0.01, 1. The last mean is one third of a kopeck.
  for (const [number, last, amount] of [
    ["01", "31", "1"],
    ["02", "29", "1"],
    ["03", "31", "1"],
    ["04", "30", "1.01"],
    ["05", "31", "2"],
  ]) {
    const statement = {
      name: `Statement 01.${number}.2016 - ${last}.${number}.2016.csv`,
      mimeType: "text/csv",
      buffer: Buffer.from(
        [
          header.join(","),
          bankRow(`01.${number}.2016`, "Покупка", amount),
          bankRow(`02.${number}.2016`, "Возврат", "1", "Продукты", "Пополнение"),
        ].join("\n"),
      ),
    };
    const preview = await page.request.post("/api/spending/preview", {
      multipart: { month: `2016-${number}`, statement },
    });
    const { preview_id, exceptions } = await preview.json();
    const { fingerprint, ordinal } = exceptions[0];
    const url = `/api/spending/preview/${preview_id}`;
    const resolved = await page.request.post(`${url}/decisions`, {
      data: { choices: [{ fingerprint, ordinal, action: "refund", category: "Продукты" }] },
    });
    expect(resolved.ok()).toBe(true);
    expect((await page.request.post(`${url}/apply`, { data: {} })).ok()).toBe(true);
  }
  for (const [month, percent, delta] of [
    ["2016-04", null, "+0,01 ₽"],
    ["2016-05", "29900.00", "+1 ₽"],
  ] as const) {
    const sample = (await (await page.request.get(`/api/spending/months/${month}`)).json())
      .comparison;
    expect(sample.average_total.amount).toBe("0.00");
    expect(sample.delta_percent).toBe(percent);
    await page.goto(`/v2/spending?month=${month}`);
    const total = page.getByRole("button", { name: /Расходы в (апреле|мае)/ });
    await expect(total).toContainText("Нет базы для %");
    await expect(total).toContainText("за 3 мес.");
    await expect(page.getByText(/Изменение итога/)).toContainText(delta);
    await total.press("Enter");
    await expect(page.getByRole("dialog")).toContainText(`${delta} · нет базы для %`);
    await page.keyboard.press("Escape");
    await expect(total).toBeFocused();
    await page.getByRole("button", { name: "%", exact: true }).click();
    await expect(page.getByRole("button", { name: /^Продукты/ })).toContainText("Нет базы");
    await expect(page.locator("body")).not.toContainText(/29\s?900/);
  }
});
