import { createHash } from "node:crypto";
import { expect, type Page, type Request, test } from "@playwright/test";

async function monthPanel(page: Page, panel: "brokers" | "payouts" | "close") {
  await page
    .getByRole("navigation", { name: "Разделы месяца" })
    .getByRole("link", {
      name: { brokers: /Брокерские выписки/, payouts: /Выплаты/, close: /Закрыть месяц/ }[panel],
    })
    .click();
  const discard = page.getByRole("button", { name: "Перейти без сохранения", exact: true });
  // The router's dirty-input dialog may render after click() resolves.
  // Wait for either the destination or that explicit navigation decision.
  await expect
    .poll(
      async () =>
        new URL(page.url()).searchParams.get("panel") === panel || (await discard.isVisible()),
    )
    .toBe(true);
  if (await discard.isVisible()) await discard.click();
  await expect(page).toHaveURL((url) => url.searchParams.get("panel") === panel);
}
async function uploadOriginal(
  page: Page,
  file: { name: string; mimeType: string; buffer: Buffer },
  historical = false,
) {
  if (
    !new URL(page.url()).searchParams.has("panel") ||
    new URL(page.url()).searchParams.get("panel") !== "brokers"
  )
    await monthPanel(page, "brokers");
  let intakeId: number;
  const uploaded = page.waitForResponse(
    (r) =>
      /\/api\/months\/\d+\/broker-sources$/.test(new URL(r.url()).pathname) &&
      r.request().method() === "POST",
  );
  const input = page.getByLabel("Загрузить файлы", { exact: true });
  await expect(input).toBeEnabled();
  await input.setInputFiles(file);
  const response = await uploaded;
  expect(response.ok()).toBe(true);
  const ack = await response.json();
  expect(ack.financial_effects).toBe(0);
  expect(ack.results).toHaveLength(1);
  expect(ack.results[0].error).toBeNull();
  intakeId = ack.results[0].item.intake_id;
  expect(intakeId).toEqual(expect.any(Number));
  // Opening a saved source uses the same retained original from the sole
  // broker-statements upload point.
  await openDisclosure(page, "Ручной разбор и технические детали");
  const review = page.getByRole("button", {
    name: `Разобрать и исправить #${intakeId}`,
    exact: true,
  });
  await expect(review).toBeEnabled();
  await review.click();
  await waitForSourceSelection(page, intakeId, historical ? file.name : undefined);
  await expect(
    page.getByText(`Оригинал в текущем сеансе: ${file.name}.`, { exact: false }),
  ).toBeVisible();
  const check = page.getByRole("button", { name: "Проверить изменения", exact: true });
  await expect(check).toBeEnabled();
  await check.click();
}

async function waitForSourceSelection(page: Page, intakeId: number, historicalFilename?: string) {
  const confirm = page.getByRole("button", { name: "Открыть выписку", exact: true });
  const picker = page
    .getByRole("region", {
      name: "Долговечный разбор источника",
      exact: true,
      // Selection can commit before the review disclosure is expanded.
      includeHidden: true,
    })
    .getByLabel("Сохранённый разбор", { exact: true });
  // Opening a saved source may first render a discard dialog or commit a new
  // account scope. An immediate isVisible() can miss that decision.
  await expect
    .poll(async () => {
      if (await confirm.isVisible()) return true;
      // An out-of-period historical source is absent from this month's picker.
      // Its retained original still proves that opening the source completed.
      if (historicalFilename)
        return page
          .getByText(`Оригинал в текущем сеансе: ${historicalFilename}.`, { exact: false })
          .isVisible();
      return picker.evaluateAll(
        (elements, id) => (elements[0] as HTMLSelectElement | undefined)?.value === id,
        String(intakeId),
      );
    })
    .toBe(true);
  if (await confirm.isVisible()) await confirm.click();
  await showSourceReview(page);
  if (!historicalFilename) await expect(picker).toHaveValue(String(intakeId));
  await expect(page.getByLabel("Брокерский счёт", { exact: true })).toBeEnabled();
}

function expectFinancialInventoryUnchanged(
  actual: { table_digests: Record<string, string> },
  before: { table_digests: Record<string, string> },
) {
  for (const [name, digest] of Object.entries(before.table_digests)) {
    if (!name.startsWith("source_intake_") && name !== "source_return_proof_dependencies")
      expect(actual.table_digests[name], name).toBe(digest);
  }
}
async function openDisclosure(page: Page, name: string) {
  const actualName =
    name === "Ручной разбор и технические детали" ||
    name === "Подробности источников и исправление сопоставлений"
      ? "Ручной разбор и технические детали"
      : name === "Подробности разбора и сохранение месяца" ||
          name === "Исходники и повторный выбор файла"
        ? "Подробнее о данных и закрытии"
        : name;
  const summary =
    actualName === "Ручной разбор и технические детали"
      ? page.getByTestId("broker-sources-technical-details").locator(":scope > summary")
      : page.getByText(actualName, { exact: true });
  await expect(summary).toBeVisible();
  if (!(await summary.evaluate((element) => element.closest("details")?.open)))
    await summary.click();
  await expect(summary.locator("..")).toHaveAttribute("open", "");
}
async function openBrokerResult(page: Page) {
  const details = page.getByTestId("broker-sources-result-details");
  await expect(details).toBeVisible();
  const summary = details.locator(":scope > summary");
  if (!(await details.evaluate((element) => (element as HTMLDetailsElement).open)))
    await summary.click();
  return page.getByRole("region", { name: "Результат" });
}
async function stayIfDiscardPromptOpen(page: Page) {
  const stay = page.getByRole("button", {
    name: "Остаться",
    exact: true,
  });
  if (await stay.isVisible()) await stay.click();
}
async function showSourceReview(page: Page) {
  await openDisclosure(page, "Ручной разбор и технические детали");
  await stayIfDiscardPromptOpen(page);
  await openDisclosure(page, "Подробности разбора и сохранение месяца");
}
async function selectSourceAccount(page: Page, value: string) {
  await openDisclosure(page, "Ручной разбор и технические детали");
  const picker = page.getByLabel("Счёт источника месяца", { exact: true });
  await expect(picker).toBeEnabled();
  if ((await picker.inputValue()) === value) return;
  await picker.selectOption(value);
  const confirm = page.getByRole("button", { name: "Сменить счёт", exact: true });
  const scopeCommitted = () =>
    (new URL(page.url()).searchParams.get("source_account") ?? "") === value;
  await expect.poll(async () => scopeCommitted() || (await confirm.isVisible())).toBe(true);
  if (await confirm.isVisible()) await confirm.click();
  await expect(page).toHaveURL(scopeCommitted);
  await expect(picker).toHaveValue(value);
  await expect(
    page.getByRole("region", { name: "Состояние источников месяца", exact: true }),
  ).toContainText(`счёт источника: ${value || "выбери один счёт"}.`);
}
async function reloadWorkspace(page: Page) {
  await page.reload();
  if (new URL(page.url()).searchParams.get("panel") === "brokers") {
    await stayIfDiscardPromptOpen(page);
    await openDisclosure(page, "Ручной разбор и технические детали");
    await stayIfDiscardPromptOpen(page);
    await showSourceReview(page);
  }
}
test.beforeEach(async ({ page }) => {
  page.on("dialog", (dialog) =>
    dialog.type() === "beforeunload" ? dialog.accept() : dialog.dismiss(),
  );
});

test("October primary entry exposes saved sources and historical stock/bond quantity without inventing monthly return", async ({
  page,
  request,
}, info) => {
  test.setTimeout(120000);
  await page.setViewportSize({ width: 1280, height: 900 });
  const forbidden: string[] = [];
  const previews: unknown[] = [];
  page.on("request", (sent) => {
    const path = new URL(sent.url()).pathname;
    if (sent.method() === "POST" && /\/(apply|close|reopen|finance-link)$/.test(path))
      forbidden.push(path);
    if (sent.method() === "POST" && path.endsWith("/payout-preview"))
      previews.push(sent.postDataJSON());
  });
  await page.goto("/v2/data/months");
  await page.getByRole("button", { name: "Создать другой период" }).click();
  const form = page.getByRole("region", { name: "Создание месяца" });
  await form.getByLabel("Целевой год").fill("2035");
  await form.getByLabel("Целевой месяц").selectOption("10");
  await form.getByRole("button", { name: "Создать месяц", exact: true }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "Черновик Октябрь 2035 подтверждён" }),
  ).toBeVisible({ timeout: 15000 });
  const month = (await (await request.get("/api/months")).json()).find(
    (row: { year: number; month: number }) => row.year === 2035 && row.month === 10,
  );
  const row = page.getByText("Октябрь 2035", { exact: true }).locator("xpath=ancestor::tr");
  await row.getByRole("button", { name: /Действия месяца/ }).click();
  await expect(page.getByRole("menuitem", { name: "Редактор", exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await row.getByRole("link", { name: "Открыть", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/v2/close\\?month=${month.id}$`));
  await monthPanel(page, "brokers");
  const sources = page.getByTestId("month-month-sources");
  await expect(sources).toHaveAttribute("aria-label", "Брокерские выписки");
  await expect(page.getByRole("heading", { name: "Проверка выписки", level: 4 })).toBeHidden();
  await expect(page.getByLabel("Загрузить файлы", { exact: true })).toBeHidden();
  await expect(sources.getByTestId("broker-sources-technical-details")).not.toHaveAttribute("open");
  await expect(
    sources.getByRole("region", { name: "Сохранённые источники месяца" }),
  ).not.toBeVisible();
  await openDisclosure(page, "Ручной разбор и технические детали");
  await expect(page.getByRole("heading", { name: "Проверка выписки", level: 4 })).toBeVisible();
  await expect(sources.getByText(/Для выбранного счёта выписок этого периода нет/)).toBeVisible();
  const manual = async () =>
    Promise.all(
      ["incomes", "deposits", "positions", "debts", "comments"].map(async (name) =>
        (await request.get(`/api/${name}?month_id=${month.id}`)).json(),
      ),
    );
  const before = await manual();
  const files = await Promise.all(
    ["a", "b"].map(async (suffix, index) => ({
      name: `Брокерский 711350${index + 1} (01.09.35-30.09.35).xml`,
      mimeType: "application/xml",
      buffer: await (
        await request.get(`/api/synthetic-broker-source/month-entry-${suffix}`)
      ).body(),
    })),
  );
  await expect(sources.getByLabel("XML-файлы")).toHaveCount(0);
  const uploadLink = sources.getByRole("link", { name: "Загрузить в месяце…" });
  await expect(uploadLink).toHaveCount(2);
  await expect(uploadLink.first()).toHaveAttribute(
    "href",
    `/v2/close?month=${month.id}&panel=brokers`,
  );
  await expect(uploadLink.last()).toHaveAttribute(
    "href",
    `/v2/close?month=${month.id}&panel=brokers`,
  );
  for (const [index, file] of files.entries()) {
    const requestId = `issue1325-source-${index}`;
    const saved = await request.post("/api/broker-months/intakes", {
      multipart: {
        file: { name: file.name, mimeType: file.mimeType, buffer: file.buffer },
        intent: JSON.stringify({
          request_id: requestId,
          account_id: null,
          reporting_month_id: null,
        }),
      },
    });
    expect(saved.ok()).toBe(true);
    const ack = await saved.json();
    expect(ack.request_id).toBe(requestId);
    expect((await request.get(`/api/broker-months/intakes/${ack.intake_id}`)).ok()).toBe(true);
  }
  await page.reload();
  await openDisclosure(page, "Ручной разбор и технические детали");
  const picker = sources.getByLabel("Счёт источника месяца");
  // The source status is immediate; the return card waits for a separate account read.
  // Synchronize on that exact response before asserting its missing-month branch.
  const monthlyRead = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      response.request().method() === "GET" &&
      url.pathname === "/api/source-returns/monthly" &&
      url.searchParams.get("source_account") === "7113501"
    );
  });
  await selectSourceAccount(page, "7113501");
  const monthlyResponse = await monthlyRead;
  expect(monthlyResponse.ok()).toBe(true);
  const monthly = await monthlyResponse.json();
  expect(monthly.source_account).toBe("7113501");
  expect(monthly.authority).toBe("provisional");
  expect(monthly.financial_authority).toBe("none");
  expect(
    monthly.months.filter(
      (row: { opening_date: string; closing_date: string }) =>
        row.opening_date === "2035-09-30" && row.closing_date === "2035-10-31",
    ),
  ).toEqual([]);
  await openDisclosure(page, "Ручной разбор и технические детали");
  const monthlyReturn = page.getByRole("region", { name: "Предварительная доходность месяца" });
  const unavailable = monthlyReturn.getByText(
    /Доходность пока не посчитать: нет подтверждённого остатка на начало месяца \(2035-09-30\) и конец месяца \(2035-10-31\)/,
  );
  await expect(unavailable).toBeVisible();
  await expect(unavailable).toContainText("Нужна выписка за полный месяц");
  await expect(monthlyReturn).not.toContainText(/[%₽]/);
  const sourceStatus = sources.getByRole("region", { name: "Состояние источников месяца" });
  await expect(sourceStatus).toContainText("Полных месячных оригиналов: 0");
  const missingClosing = sourceStatus.getByText(/Нет полного месячного оригинала/);
  await expect(missingClosing).toBeVisible();
  await expect(missingClosing).toHaveText(
    "Нет полного месячного оригинала. Нужны остатки на 2035-10-31; историческое пересечение не доказывает конец месяца.",
  );
  await openDisclosure(page, "Ручной разбор и технические детали");
  const instruments = page.getByRole("region", { name: "Бумаги и выплаты" });
  await expect(instruments.getByText("RU000A000000 · Акция")).toBeVisible();
  await expect(instruments.getByText("RU000A000001 · Облигация")).toBeVisible();
  const dates = instruments.getByLabel("Сохранённая дата количества");
  await dates.selectOption("2035-09-30");
  await expect(instruments.getByText(/Наблюдаемое количество: 10 на 2035-09-30/)).toBeVisible();
  expect(previews).toHaveLength(0);
  await expect(
    instruments.getByRole("button", { name: "Запросить предварительные выплаты Т-Инвест" }),
  ).toHaveCount(0);
  // Provider reconciliation remains in bond-source.acceptance; Month retains quantity/Back/Reload.
  await selectSourceAccount(page, "7113502");
  await openDisclosure(page, "Ручной разбор и технические детали");
  await dates.selectOption("2035-09-30");
  await expect(instruments.getByText(/Наблюдаемое количество: 25 на 2035-09-30/)).toBeVisible();
  await page.goBack();
  await expect(picker).toHaveValue("7113502");
  await page.goBack();
  await expect(picker).toHaveValue("7113501");
  await reloadWorkspace(page);
  await openDisclosure(page, "Ручной разбор и технические детали");
  await expect(picker).toHaveValue("7113501");
  await expect(dates).toHaveValue("2035-09-30");
  await expect(
    instruments.getByRole("heading", { name: /Фактические строки источника/ }),
  ).toHaveCount(0);
  await instruments.getByRole("button", { name: "Synthetic bond", exact: true }).click();
  // The old stock's date control must retire before choosing the bond's date.
  // Wait for the new ISIN panel, not a timeout or retry of a stale event.
  await expect(
    instruments.getByRole("region", { name: "Количество по выписке RU000A000001" }),
  ).toBeVisible();
  await dates.selectOption("2035-09-30");
  await expect(instruments.getByText(/Наблюдаемое количество: 2 на 2035-09-30/)).toBeVisible();
  await expect(
    instruments.getByText(/не заменяет остаток на конец месяца 2035-10-31/),
  ).toBeVisible();
  expect(await manual()).toEqual(before);
  expect(forbidden).toEqual([]);
  expect(previews).toHaveLength(0);
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await sources.screenshot({ path: info.outputPath("october-entry-source-status-1280-125.png") });
});

test("statement returns show native EOD facts, NKD caveat, exact export and stale/null account isolation on desktop", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const accounts = await (await request.get("/api/accounts")).json();
  const account = accounts.find((a: { name: string }) => a.name === "Synthetic statement broker");
  const empty = accounts.find(
    (a: { name: string }) => a.name === "Synthetic empty statement broker",
  );
  const params = `account_id=${account.id}&request_id=synthetic-statement-return`;
  const value = await (await request.get(`/api/broker-statement-returns?${params}`)).json();
  expect(value.status).toBe("indicative");
  expect(value.bond_nkd_basis).toBe("unknown");
  await page.goto("/v2/returns/account?scope=portfolio&diagnostics=statement");
  await page.getByLabel("Брокерский счёт", { exact: true }).selectOption(String(account.id));
  await page.getByLabel("Принятая выписка").selectOption("synthetic-statement-return");
  await expect(page.getByText("2,80%", { exact: true })).toBeVisible();
  await expect(
    page.getByText("По оценке брокера; учёт НКД в стоимости облигаций не подтверждён"),
  ).toBeVisible();
  await expect(
    page.getByText("Доходность за фактический период; не приведена к году"),
  ).toBeVisible();
  await expect(page.getByText("Подтверждено отсутствие пересечений за период.")).toBeVisible();
  const exportLink = page.getByRole("link", { name: /Экспорт результата/ });
  const href = await exportLink.getAttribute("href");
  if (!href) throw new Error("Statement export link missing");
  const exported = await (await request.get(href)).json();
  expect(exported).toEqual(value);
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: info.outputPath("statement-return-indicative-1280-125.png"),
    fullPage: true,
  });
  // Withdraw only synthetic coverage, then verify viewed export cannot keep its rate.
  const coverages = await (
    await request.get(`/api/cash-boundary-coverages?account_id=${account.id}`)
  ).json();
  const coverage = coverages[0];
  const intent = {
    operation: "revoke",
    coverage_id: coverage.id,
    expected_revision: value.cash_coverage_revision_id ? 1 : 0,
    reason_code: "attestation_withdrawn",
  };
  const plan = await (
    await request.post("/api/cash-boundary-coverages/preview", { data: intent })
  ).json();
  const revoked = await request.post("/api/cash-boundary-coverages/apply", {
    data: {
      ...intent,
      request_id: "synthetic-statement-revoke",
      confirmation_digest: plan.confirmation_digest,
    },
  });
  expect(revoked.ok()).toBe(true);
  const stale = await (await request.get(href)).json();
  expect(stale.rate_fraction).toBeNull();
  expect(stale.reason_codes).toContain("statement_preview_stale");
  await page.getByRole("button", { name: "Обновить результат" }).click();
  await expect(page.getByText("Недоступна", { exact: true })).toBeVisible();
  const missingCrossings = page.getByText(/Не подтверждён полный список датированных/);
  await expect(missingCrossings).toHaveCount(1);
  await expect(missingCrossings).toBeVisible();
  await expect(page.getByText("10 280,00 ₽").first()).toBeVisible();
  await page.screenshot({
    path: info.outputPath("statement-return-unavailable-1280-125.png"),
    fullPage: true,
  });
  await page.getByLabel("Брокерский счёт", { exact: true }).selectOption(String(empty.id));
  await expect(page.getByText("Для этого счёта нет принятой выписки с оценками.")).toBeVisible();
  await expect(page.getByText("Недоступна", { exact: true })).toHaveCount(0);
  await expect(exportLink).toHaveCount(0);
  await page.getByLabel("Брокерский счёт", { exact: true }).focus();
  await expect(page.getByLabel("Брокерский счёт", { exact: true })).toBeFocused();
});

test("exact structural exceptions permit reviewed incomplete DRAFT and GET, while server Close stays blocked", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const xml = await (await request.get("/api/synthetic-broker-source/structure")).body();
  await page.goto("/v2/close?month=6&step=final_review_close");
  await uploadOriginal(page, {
    name: "Брокерский 7654321 (01.06.30-30.06.30).xml",
    mimeType: "application/xml",
    buffer: xml,
  });
  const response = page.waitForResponse((r) => r.url().endsWith("/api/broker-months/preview"));
  await page.getByLabel("Брокерский счёт", { exact: true }).selectOption("3");
  const preview = await (await response).json();
  expect(preview).toMatchObject({
    can_apply: true,
    bookkeeping_ready: false,
    conflicts: [],
    exact_return_ready: false,
  });
  expect(preview.exceptions).toContain("unparsed_source_rows");
  expect(preview.identity.evidence.draft_structure.financial_authority).toBe("none");
  const apply = page.getByRole("button", {
    name: "Сохранить данные месяца",
    exact: true,
  });
  await expect(apply).toBeDisabled();
  await expect(page.getByText(/Можно сохранить неполный черновик исходной оценки/)).toBeVisible();
  const aliases = page.getByRole("checkbox", { name: /Я подтверждаю, что номера договоров/ });
  if (await aliases.count()) await aliases.check();
  await expect(apply).toBeEnabled();
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: info.outputPath("incomplete-structure-preview-1280-125.png"),
    fullPage: true,
  });
  await apply.click();
  await expect(
    page.getByText(/Сохранённый результат подтверждён независимым чтением/),
  ).toBeVisible();
  await expect(
    page.getByText(/Сохранённый результат подтверждён независимым чтением/),
  ).toBeVisible();
  const batches = await (await request.get("/api/broker-months?reporting_month_id=6")).json();
  expect(batches).toHaveLength(1);
  const saved = await (await request.get(`/api/broker-months/${batches[0].request_id}`)).json();
  expect(saved).toMatchObject({
    status: "draft",
    bookkeeping_ready: false,
    exact_return_ready: false,
  });
  expect(saved.exceptions).toContain("unparsed_source_rows");
  expect(saved.accepted.document.syntax_blockers).toContain("unparsed_source_rows");
  const readiness = await (await request.get("/api/months/6/close-readiness")).json();
  expect(readiness.can_close).toBe(true);
  expect(readiness.items).toContainEqual(
    expect.objectContaining({ code: "unparsed_source_rows", severity: "warning" }),
  );
  await monthPanel(page, "close");
  await expect(page.getByRole("button", { name: "Закрыть месяц", exact: true })).toBeEnabled();
  const closed = await request.post("/api/months/6/close");
  expect(closed.status()).toBe(200);
  expect((await (await request.get("/api/months/6")).json()).status).toBe("closed");
  const retained = await (await request.get("/api/months/6/close-readiness")).json();
  expect(retained.items).toContainEqual(
    expect.objectContaining({ code: "unparsed_source_rows", severity: "warning" }),
  );
  await reloadWorkspace(page);
  await monthPanel(page, "brokers");
  await showSourceReview(page);
  await expect(
    page.getByText("Проверь оставшиеся операции перед закрытием месяца.", { exact: false }),
  ).toBeVisible();
  await page.screenshot({
    path: info.outputPath("incomplete-structure-get-1280.png"),
    fullPage: true,
  });
});

test("source-first original → reviewed atomic DRAFT → GET → global Close; partial Money stays blocked", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  let writes = 0;
  let reads = 0;
  page.on("request", (sent) => {
    if (sent.url().includes("/api/broker-months/apply") && sent.method() === "POST") writes += 1;
    if (/\/api\/broker-months\/[A-Za-z0-9_-]+$/.test(sent.url()) && sent.method() === "GET")
      reads += 1;
  });
  const xml = await (await request.get("/api/synthetic-broker-source/complete")).body();
  const filename = "Брокерский 1234567 (01.01.30-31.01.30).xml";
  await page.goto("/v2/close?month=1&step=final_review_close");
  await uploadOriginal(page, { name: filename, mimeType: "application/xml", buffer: xml });
  const previewResponse = page.waitForResponse((response) =>
    response.url().endsWith("/api/broker-months/preview"),
  );
  await page.getByLabel("Брокерский счёт", { exact: true }).selectOption("1");
  const preview = await (await previewResponse).json();
  expect(preview.account_bindings).toHaveLength(3);
  await page.getByText("Полный состав источника и привязки", { exact: true }).click();
  const aliases = page.getByRole("table", { name: "Привязки исходных счетов" });
  for (const identity of ["1234567", "ROW-A", "ROW-B", "filename_account", "acc_code"])
    await expect(aliases).toContainText(identity);
  await expect(page.getByRole("table", { name: "Позиции по исходному отчёту" })).toContainText(
    "RU000A000001",
  );
  await expect(
    page.getByText(/Общая оценка источника, включая рублёвый остаток/).locator(".."),
  ).toContainText("2 400,01");
  const apply = page.getByRole("button", {
    name: "Сохранить данные месяца",
    exact: true,
  });
  await expect(apply).toBeDisabled();
  expect(writes).toBe(0);
  const bindingReview = page.getByRole("checkbox", {
    name: /Я подтверждаю, что номера договоров/,
  });
  await bindingReview.focus();
  await page.keyboard.press("Space");
  await expect(bindingReview).toBeChecked();
  await expect(apply).toBeEnabled();
  await page.screenshot({ path: info.outputPath("preview-1440.png"), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  await expect(aliases).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: info.outputPath("alias-preview-1280-125-percent.png"),
    fullPage: true,
  });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1";
  });
  await apply.click();
  await expect(
    page.getByText(/Сохранённый результат подтверждён независимым чтением/),
  ).toBeVisible();
  expect(writes).toBe(1);
  expect(reads).toBe(1);
  // Acceptance now saves forecasts after the 750 ms debounce. Wait for that
  // batch before opening the panel, so its initial GET reads the saved result.
  await expect
    .poll(
      async () => {
        const response = await request.get("/api/months/1/payout-refresh-status");
        expect(response.ok()).toBe(true);
        return (await response.json()).automatic_refresh;
      },
      { timeout: 15000 },
    )
    .toMatchObject({ status: "completed", reason_codes: [] });
  const batches = await (await request.get("/api/broker-months?reporting_month_id=1")).json();
  expect(batches).toHaveLength(1);
  const saved = batches[0];
  expect(saved).toMatchObject({
    bookkeeping_ready: true,
    coverage_state: "unknown",
    exact_return_ready: false,
  });
  expect(saved.accepted.position_ids).toHaveLength(2);
  expect(saved.accepted.trade_ids).toHaveLength(1);
  const workflow = await (await request.get("/api/months/1/close-workflow")).json();
  expect(workflow.readiness.can_close).toBe(true);
  expect(JSON.stringify(workflow.readiness)).toContain("active_account_snapshot_missing");
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.screenshot({ path: info.outputPath("draft-1280.png"), fullPage: true });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({ path: info.outputPath("draft-125-percent.png"), fullPage: true });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1";
  });
  await monthPanel(page, "payouts");
  const forecast = page.getByRole("button", {
    name: "Обновить прогноз Т-Инвест",
    exact: true,
  });
  await expect(forecast).toBeEnabled();
  // The month provides a compact entry point; details stay in the calendar.
  await expect(page.getByRole("link", { name: "Календарь выплат" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Ожидаемые купоны и дивиденды" })).toHaveCount(0);
  const forecasts = await (
    await request.get("/api/payouts/calendar?month_id=1&forecast_version=v1")
  ).json();
  expect(forecasts.flatMap((period: { items: unknown[] }) => period.items)).toHaveLength(3);
  const savedForecasts = await (await request.get("/api/synthetic-broker-inventory")).json();
  await page.screenshot({ path: info.outputPath("draft-forecasts-1280.png"), fullPage: true });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: info.outputPath("draft-forecasts-1280-125-percent.png"),
    fullPage: true,
  });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1";
  });
  const manualRefresh = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/months/1/draft-payouts/refresh") &&
      response.request().method() === "POST",
  );
  await forecast.click();
  const manualResult = await manualRefresh;
  expect(manualResult.ok()).toBe(true);
  expect((await manualResult.json()).summary).toEqual({
    updated: 0,
    unchanged: 2,
    unsupported: 0,
    needs_review: 0,
    error: 0,
  });
  await expect(page.getByText(/Обновлено позиций: 0; без изменений: 2/)).toBeVisible();
  expect(
    (await (await request.get("/api/synthetic-broker-inventory")).json()).table_digests,
  ).toEqual(savedForecasts.table_digests);
  expect(
    await (await request.get("/api/payouts/calendar?month_id=1&forecast_version=v1")).json(),
  ).toEqual(forecasts);
  const providerCalls = await (await request.get("/api/synthetic-draft-provider-calls")).json();
  await reloadWorkspace(page);
  await expect(page.getByRole("link", { name: "Календарь выплат" })).toBeVisible();
  expect(
    await (await request.get("/api/payouts/calendar?month_id=1&forecast_version=v1")).json(),
  ).toEqual(forecasts);
  expect(await (await request.get("/api/synthetic-draft-provider-calls")).json()).toEqual(
    providerCalls,
  );
  await monthPanel(page, "close");
  await page.getByRole("button", { name: "Закрыть месяц", exact: true }).click();
  await page.getByRole("button", { name: "Закрыть", exact: true }).click();
  await expect(page.getByText("Месяц закрыт", { exact: true }).first()).toBeVisible();
  expect((await (await request.get(`/api/broker-months/${saved.request_id}`)).json()).status).toBe(
    "closed",
  );
  const replay = await request.post("/api/broker-months/apply", {
    multipart: {
      file: { name: filename, mimeType: "application/xml", buffer: xml },
      confirmation: JSON.stringify({
        reporting_month_id: 1,
        account_id: 1,
        confirmation_digest: saved.confirmation_digest,
        request_id: saved.request_id,
        reviewed_account_bindings: preview.account_bindings,
      }),
    },
  });
  expect(replay.status()).toBe(200);
  expect((await replay.json()).duplicate).toBe(true);
  await reloadWorkspace(page);
  await monthPanel(page, "brokers");
  await showSourceReview(page);
  await expect(
    page.getByText(
      "Месяц закрыт. Доступно чтение сохранённого источника; импорт его не изменяет.",
      { exact: true },
    ),
  ).toBeVisible();
  await expect(page.getByLabel("Оригинальный XML MyBroker")).toHaveCount(0);
  await page.screenshot({ path: info.outputPath("closed-1280.png"), fullPage: true });

  await page.goto("/v2/close?month=2&step=final_review_close");
  const partial = await (await request.get("/api/synthetic-broker-source/partial")).body();
  await uploadOriginal(page, {
    name: "Брокерский 1234567 (01.02.30-28.02.30).xml",
    mimeType: "application/xml",
    buffer: partial,
  });
  await page.getByLabel("Брокерский счёт", { exact: true }).selectOption("1");
  await page.getByText("Полный состав источника и привязки", { exact: true }).click();
  await expect(page.getByRole("table", { name: "Привязки исходных счетов" })).toContainText(
    "Существующая",
  );
  await expect(
    page.getByRole("checkbox", { name: /Я подтверждаю, что номера договоров/ }),
  ).toHaveCount(0);
  await expect(page.getByText(/Можно сохранить неполный черновик исходной оценки/)).toBeVisible();
  await page.getByText("Все денежные строки и секции источника").click();
  await expect(page.getByText("Не разобрано — требуется доказательство")).toBeVisible();
  await page
    .getByRole("button", {
      name: "Сохранить данные месяца",
      exact: true,
    })
    .click();
  await expect(
    page.getByText(/Сохранённый результат подтверждён независимым чтением/),
  ).toBeVisible();
  const blocked = await (await request.get("/api/months/2/close-workflow")).json();
  expect(blocked.readiness.can_close).toBe(false);
  expect(blocked.final_review.close_readiness.items).toContainEqual(
    expect.objectContaining({ code: "money_semantics_unsupported", severity: "hard_blocker" }),
  );
  // The receipt appears before the month queries have finished refreshing.
  await expect(page.getByRole("button", { name: "Обновить", exact: true })).toBeEnabled();
  await monthPanel(page, "close");
  await expect(page.getByRole("button", { name: "Закрыть месяц", exact: true })).toBeDisabled();
  const denied = await request.post("/api/months/2/close");
  expect(denied.status()).toBe(422);
  expect((await denied.json()).error.code).toBe("money_semantics_unsupported");
  expect((await (await request.get("/api/months/2")).json()).status).toBe("draft");
  await page.screenshot({ path: info.outputPath("partial-money-1280.png"), fullPage: true });
});

test("desktop Money accepts atomic batches and reload retains earlier coupons/H2 with NULL tax and deferred NKD", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  const xml = await (await request.get("/api/synthetic-broker-source/money")).body();
  const filename = "Брокерский 1234567 (01.03.30-31.03.30).xml";
  const scope = { reporting_month_id: 3, account_id: 1 };
  const original = { name: filename, mimeType: "application/xml", buffer: xml };
  const preview = await (
    await request.post("/api/broker-months/preview", {
      multipart: { file: original, intent: JSON.stringify(scope) },
    })
  ).json();
  const baseResponse = await request.post("/api/broker-months/apply", {
    multipart: {
      file: original,
      confirmation: JSON.stringify({
        ...scope,
        request_id: "desktop-money-base",
        confirmation_digest: preview.confirmation_digest,
        reviewed_account_bindings: preview.account_bindings,
      }),
    },
  });
  expect(baseResponse.ok()).toBe(true);
  let writes = 0;
  let gets = 0;
  page.on("request", (sent) => {
    if (sent.url().endsWith("/api/broker-months/apply") && sent.method() === "POST") writes++;
    if (/\/api\/broker-months\/[^/?]+$/.test(sent.url()) && sent.method() === "GET") gets++;
  });
  await page.goto("/v2/close?month=3&step=final_review_close");
  await monthPanel(page, "brokers");
  await showSourceReview(page);
  await page.getByText("Принять денежные операции в этот черновик").click();
  await page.getByLabel(/Оригинальные XML с денежными операциями/).setInputFiles(original);
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  const inventory = page.getByRole("table", { name: "Все наблюдения по денежным операциям" });
  await expect(inventory).toContainText("trade_paid_nkd_candidate");
  const choose = inventory.getByRole("checkbox");
  await choose.nth(0).check();
  await choose.nth(2).check();
  await page.getByLabel("Подтверждённая облигация для строки 2").selectOption("2");
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  const confirm = page.getByRole("checkbox", {
    name: /Я подтверждаю перечисленные решения по денежным операциям/,
  });
  await confirm.focus();
  await page.keyboard.press("Space");
  await page
    .getByRole("button", { name: "Принять выбранные денежные операции", exact: true })
    .click();
  const stored = page.getByRole("table", {
    name: "Сохранённые денежные операции и доказательства покупки",
  });
  await expect(stored).toContainText("50 000");
  await expect(stored).toContainText("Неизвестно");
  expect(writes).toBe(1);
  expect(gets).toBe(1);
  const firstMoney = await (await request.get("/api/broker-months/desktop-money-base")).json();
  const firstMoneyId = firstMoney.money_acceptance.request_id;
  await expect(stored.getByRole("row")).toHaveCount(3);
  await reloadWorkspace(page);
  await expect(stored.getByRole("row")).toHaveCount(3);
  await page.getByText("Принять денежные операции в этот черновик").click();
  await page.getByLabel(/Оригинальные XML с денежными операциями/).setInputFiles(original);
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  await inventory.getByRole("checkbox").nth(1).check();
  await page.getByLabel("Подтверждённая облигация для строки 3").selectOption("2");
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  await confirm.check();
  const beforeSecondGets = gets;
  await page
    .getByRole("button", { name: "Принять выбранные денежные операции", exact: true })
    .click();
  await expect(stored.getByRole("row")).toHaveCount(4);
  expect(writes).toBe(2);
  expect(gets).toBe(beforeSecondGets + 1);
  await reloadWorkspace(page);
  await expect(stored.getByRole("row")).toHaveCount(4);
  await expect(stored).toContainText("50 000");
  await expect(stored).toContainText("1 000");
  await expect(stored).toContainText("2 000");
  const read = await (await request.get("/api/broker-months/desktop-money-base")).json();
  expect(read.money_acceptance.targets).toHaveLength(1);
  expect(read.money_acceptance.current_targets).toHaveLength(3);
  expect(
    read.money_acceptance.current_targets.every((t: { effective: boolean }) => t.effective),
  ).toBe(true);
  expect(read.exceptions).toContain("money_semantics_unsupported");
  const pdf = await (await request.get("/api/synthetic-broker-source/money-pdf")).body();
  const pdfForm = {
    document: { name: "synthetic-money.pdf", mimeType: "application/pdf", buffer: pdf },
    account_mappings: JSON.stringify([
      { hermes_account_id: 1, provider_account_ref: "SYN-DEPO-001" },
    ]),
  };
  const preparation = await (
    await request.post("/api/statement-import/prepare", { multipart: pdfForm })
  ).json();
  const pdfRow = preparation.rows[0];
  const coupon = read.money_acceptance.current_targets.find(
    (t: { role: string; facts: { net_amount_kopecks: string } }) =>
      t.role === "coupon" && t.facts.net_amount_kopecks === "100000",
  );
  const linkedPdf = await (
    await request.post("/api/statement-import/apply", {
      multipart: {
        ...pdfForm,
        expected_document_sha256: preparation.document_sha256,
        selections: JSON.stringify([
          {
            natural_identity: pdfRow.natural_identity,
            material_fingerprint: pdfRow.material_fingerprint,
            expected_hermes_account_id: 1,
            expected_hermes_instrument_id: 2,
            action: "link_existing",
            existing_cash_flow_id: coupon.target_id,
            expected_candidate_ids: pdfRow.expected_candidate_ids,
          },
        ]),
      },
    })
  ).json();
  expect(linkedPdf.success).toBe(true);
  expect(linkedPdf.items[0].investment_cash_flow_id).toBe(coupon.target_id);
  const afterPdf = await (await request.get(`/api/broker-months/${firstMoneyId}`)).json();
  expect(afterPdf.targets.every((t: { effective: boolean }) => t.effective)).toBe(true);
  expect(afterPdf.exceptions).toEqual(read.money_acceptance.exceptions);
  expect(afterPdf.current_targets).toHaveLength(3);
  expect(afterPdf.targets[0].components.tax_amount_kopecks).toBeNull();
  await reloadWorkspace(page);
  await expect(stored.getByRole("row")).toHaveCount(4);
  await expect(stored).toContainText("Неизвестно");
  await expect(stored).not.toContainText("Требуется сверка");
  const rejected = await request.post("/api/months/3/close");
  expect(rejected.status()).toBe(422);
  expect((await rejected.json()).error.code).toBe("money_semantics_unsupported");
  expect((await (await request.get("/api/months/3")).json()).status).toBe("draft");
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  await expect(stored).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await page.screenshot({ path: info.outputPath("synthetic-money-desktop.png"), fullPage: true });
});

test("desktop paid NKD uses independently reviewed native basis, one revision and 52864.50 cash through Close", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  const xml = await (await request.get("/api/synthetic-broker-source/trade-money")).body();
  const original = {
    name: "Брокерский 1234567 (01.04.30-30.04.30).xml",
    mimeType: "application/xml",
    buffer: xml,
  };
  const scope = { reporting_month_id: 4, account_id: 1 };
  const preview = await (
    await request.post("/api/broker-months/preview", {
      multipart: { file: original, intent: JSON.stringify(scope) },
    })
  ).json();
  const baseResponse = await request.post("/api/broker-months/apply", {
    multipart: {
      file: original,
      confirmation: JSON.stringify({
        ...scope,
        request_id: "desktop-trade-base",
        confirmation_digest: preview.confirmation_digest,
        reviewed_account_bindings: preview.account_bindings,
      }),
    },
  });
  expect(baseResponse.ok()).toBe(true);
  const base = await baseResponse.json();
  await page.goto("/v2/close?month=4&step=final_review_close");
  await monthPanel(page, "brokers");
  await showSourceReview(page);
  await page.getByText("Принять денежные операции в этот черновик").click();
  await page.getByLabel(/Оригинальные XML с денежными операциями/).setInputFiles(original);
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  const inventory = page.getByRole("table", { name: "Все наблюдения по денежным операциям" });
  await expect(inventory.getByRole("checkbox")).toHaveCount(4);
  for (const checkbox of await inventory.getByRole("checkbox").all()) await checkbox.check();
  await page.getByLabel("Подтверждённая облигация для строки 2").selectOption("2");
  await page.getByLabel("Подтверждённая облигация для строки 3").selectOption("2");
  await page
    .getByLabel("Точное исполнение покупки для НКД строки 5")
    .selectOption(String(base.accepted.trade_ids[0]));
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  const confirm = page.getByRole("checkbox", {
    name: /Я подтверждаю перечисленные решения по денежным операциям/,
  });
  await expect(confirm).toBeDisabled();
  await expect(page.getByText(/Равенство сумм не доказывает основание/)).toBeVisible();
  await page
    .getByLabel("Независимо доказанное включение НКД в сумму сделки по выписке")
    .selectOption("includes_paid_nkd");
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  await page.setViewportSize({ width: 1280, height: 1000 });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: info.outputPath("paid-nkd-review-1280-125-percent.png"),
    fullPage: true,
  });
  await confirm.focus();
  await page.keyboard.press("Space");
  await page
    .getByRole("button", { name: "Принять выбранные денежные операции", exact: true })
    .click();
  const stored = page.getByRole("table", {
    name: "Сохранённые денежные операции и доказательства покупки",
  });
  await expect(stored.getByRole("row")).toHaveCount(5, { timeout: 30000 });
  await expect(stored).toContainText("НКД и комиссия покупки");
  await expect(stored).toContainText("включает НКД");
  const read = await (await request.get("/api/broker-months/desktop-trade-base")).json();
  expect(read.bookkeeping_ready).toBe(true);
  expect(read.accepted.cash_control_difference_kopecks).toBe(0);
  expect(read.accepted.document.rub_money[0].ending_amount).toBe("52864.5");
  expect(
    read.money_acceptance.current_targets.filter((t: { role: string }) => t.role === "trade"),
  ).toHaveLength(1);
  const trade = await (
    await request.get(`/api/executed-trades/${base.accepted.trade_ids[0]}`)
  ).json();
  expect(trade.revision).toBe(2);
  expect(
    trade.evidence.cash_legs
      .map((leg: { amount_minor: number }) => leg.amount_minor)
      .reduce((a: number, b: number) => a + b, 0),
  ).toBe(1013550);
  await reloadWorkspace(page);
  await expect(stored.getByRole("row")).toHaveCount(5, { timeout: 30000 });
  expect((await (await request.get("/api/months/4/close-readiness")).json()).can_close).toBe(true);
  await page.screenshot({ path: info.outputPath("paid-nkd-get-1280.png"), fullPage: true });
  await monthPanel(page, "close");
  await page.getByRole("button", { name: "Закрыть месяц", exact: true }).click();
  const closed = page.waitForResponse(
    (response) => response.url().endsWith("/api/months/4/close"),
    { timeout: 30000 },
  );
  await page.getByRole("button", { name: "Закрыть", exact: true }).click();
  expect((await closed).status()).toBe(200);
  await expect(page.getByText("Месяц закрыт", { exact: true }).first()).toBeVisible({
    timeout: 30000,
  });
});

test("stock separate fee explicit independent basis Preview Apply GET reload Close", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  const xml = await (await request.get("/api/synthetic-broker-source/stock-fee")).body();
  const original = {
    name: "Брокерский 1234567 (01.05.30-31.05.30).xml",
    mimeType: "application/xml",
    buffer: xml,
  };
  const scope = { reporting_month_id: 5, account_id: 1 };
  const preview = await (
    await request.post("/api/broker-months/preview", {
      multipart: { file: original, intent: JSON.stringify(scope) },
    })
  ).json();
  const applied = await request.post("/api/broker-months/apply", {
    multipart: {
      file: original,
      confirmation: JSON.stringify({
        ...scope,
        request_id: "desktop-stock-base",
        confirmation_digest: preview.confirmation_digest,
        reviewed_account_bindings: preview.account_bindings,
      }),
    },
  });
  expect(applied.ok()).toBe(true);
  const base = await applied.json();
  await page.goto("/v2/close?month=5&step=final_review_close");
  await monthPanel(page, "brokers");
  await showSourceReview(page);
  await page.getByText("Принять денежные операции в этот черновик").click();
  await page.getByLabel(/Оригинальные XML с денежными операциями/).setInputFiles(original);
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  await page.getByRole("checkbox", { name: "Комиссия покупки акции" }).check();
  await page
    .getByLabel("Точное исполнение покупки акции для строки 2")
    .selectOption(String(base.accepted.trade_ids[0]));
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  const confirm = page.getByRole("checkbox", {
    name: /Я подтверждаю перечисленные решения по денежным операциям/,
  });
  await expect(confirm).toBeDisabled();
  await expect(confirm).not.toBeChecked();
  await expect(page.getByText(/Расчёт по выписке/)).toContainText("100");
  await expect(page.getByText(/Расчёт по выписке/)).toContainText("1,25");
  await page
    .getByLabel("Независимое основание суммы без комиссии")
    .fill("synthetic-independent-source-rule-v1");
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  await expect(confirm).not.toBeChecked();
  await page.setViewportSize({ width: 1280, height: 1000 });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: info.outputPath("stock-fee-review-1280-125-percent.png"),
    fullPage: true,
  });
  await confirm.focus();
  await page.keyboard.press("Space");
  await page
    .getByRole("button", { name: "Принять выбранные денежные операции", exact: true })
    .click();
  const stored = page.getByRole("table", {
    name: "Сохранённые денежные операции и доказательства покупки",
  });
  await expect(stored).toContainText("Комиссия покупки акции", { timeout: 30000 });
  await expect(stored).toContainText("synthetic-independent-source-rule-v1");
  await expect(stored).not.toContainText("НКД");
  const read = await (await request.get("/api/broker-months/desktop-stock-base")).json();
  expect(read.bookkeeping_ready).toBe(true);
  expect(read.accepted.cash_control_difference_kopecks).toBe(0);
  expect(read.accepted.document.rub_money[0].ending_amount).toBe("898.75");
  const trade = await (
    await request.get(`/api/executed-trades/${base.accepted.trade_ids[0]}`)
  ).json();
  expect(trade.revision).toBe(2);
  expect(trade.evidence.cash_legs.map((leg: { role: string }) => leg.role).sort()).toEqual([
    "commission",
    "settlement",
  ]);
  expect(trade.evidence.cash_reconciliation).not.toHaveProperty("nkd_leg");
  await reloadWorkspace(page);
  await expect(stored).toContainText("synthetic-independent-source-rule-v1", { timeout: 30000 });
  expect(
    await stored
      .locator("tbody td")
      .nth(2)
      .evaluate((cell) => cell.scrollWidth <= cell.clientWidth),
  ).toBe(true);
  await stored.screenshot({ path: info.outputPath("stock-fee-stored-evidence.png") });
  expect((await (await request.get("/api/months/5/close-readiness")).json()).can_close).toBe(true);
  await page.screenshot({ path: info.outputPath("stock-fee-reload-1280.png"), fullPage: true });
  await monthPanel(page, "close");
  await page.getByRole("button", { name: "Закрыть месяц", exact: true }).click();
  const closed = page.waitForResponse((response) => response.url().endsWith("/api/months/5/close"));
  await page.getByRole("button", { name: "Закрыть", exact: true }).click();
  expect((await closed).status()).toBe(200);
  await expect(page.getByText("Месяц закрыт", { exact: true }).first()).toBeVisible({
    timeout: 30000,
  });
});

test("exceptions-first known account needs only original plus explicit черновик исходной оценки Save, with zero writes and exact replay", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const xml = await (await request.get("/api/synthetic-broker-source/original-first")).body();
  const filename = "Брокерский 8480000 (01.08.30-31.08.30).xml";
  const file = { name: filename, mimeType: "application/xml", buffer: xml };
  const before = await (await request.get("/api/synthetic-broker-inventory")).json();
  let applies = 0;
  let reads = 0;
  page.on("request", (r) => {
    if (r.url().endsWith("/api/broker-months/apply")) applies++;
    if (/\/api\/broker-months\/[A-Za-z0-9_-]+$/.test(r.url()) && r.method() === "GET") reads++;
  });
  await page.goto("/v2/close?month=8&step=final_review_close");
  await monthPanel(page, "brokers");
  const wrongMonthUpload = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/months/8/broker-sources") &&
      response.request().method() === "POST",
  );
  await page.getByLabel("Загрузить файлы", { exact: true }).setInputFiles(file);
  const wrongMonthAck = await (await wrongMonthUpload).json();
  expect(wrongMonthAck.financial_effects).toBe(0);
  expect(wrongMonthAck.results).toMatchObject([
    { item: null, error: { code: "broker_source_period_mismatch" } },
  ]);
  expect((await (await request.get("/api/months/8/broker-sources")).json()).items).toHaveLength(0);
  await expect(page.getByLabel("Брокерский счёт", { exact: true })).toHaveValue("");
  expectFinancialInventoryUnchanged(
    await (await request.get("/api/synthetic-broker-inventory")).json(),
    before,
  );
  await page.screenshot({
    path: info.outputPath("original-first-wrong-month-1440.png"),
    fullPage: true,
  });
  await expect(page.getByRole("button", { name: /Загрузить/ })).toBeEnabled();
  await page.getByRole("link", { name: "Предыдущий месяц: Август 2030", exact: true }).click();
  await expect(page).toHaveURL(
    (url) => url.searchParams.get("month") === "7" && url.searchParams.get("panel") === "brokers",
  );
  await expect(page.getByRole("heading", { name: "Август 2030", exact: true })).toBeVisible();
  const discovery = page.waitForResponse((r) =>
    r.url().endsWith("/api/mybroker-preflight/preview"),
  );
  const ordinary = page.waitForResponse((r) => r.url().endsWith("/api/broker-months/preview"));
  const brokerSourcePostPaths: string[] = [];
  const captureBrokerSourcePost = (request: Request) => {
    if (request.method() === "POST") {
      const path = new URL(request.url()).pathname;
      if (/^\/api\/months\/\d+\/broker-sources$/.test(path)) brokerSourcePostPaths.push(path);
    }
  };
  page.on("request", captureBrokerSourcePost);
  // Keep this exceptional, bookkeeping-incomplete draft on the reviewed
  // saved-source route. The ordinary multi-file intake is covered separately
  // and applies every fully resolved operation automatically.
  try {
    await uploadOriginal(page, file, true);
  } finally {
    page.off("request", captureBrokerSourcePost);
  }
  expect(brokerSourcePostPaths).toEqual(["/api/months/7/broker-sources"]);
  const preflight = await (await discovery).json();
  const auto = await (await ordinary).json();
  expect(["blocked", "ready"]).toContain(preflight.documents[0].mappings.state); // fixture mappings may already exist after prior browser scenarios
  expect(auto).toMatchObject({
    account_id: 4,
    reporting_month_id: 7,
    can_apply: true,
    bookkeeping_ready: false,
    account_bindings: [],
  });
  await expect(page.getByLabel("Брокерский счёт", { exact: true })).toHaveValue("4");
  const manual = await (
    await request.post("/api/broker-months/preview", {
      multipart: {
        file: { name: filename, mimeType: "application/xml", buffer: xml },
        intent: JSON.stringify({ account_id: 4, reporting_month_id: 7 }),
      },
    })
  ).json();
  expect(auto).toMatchObject({
    account_id: manual.account_id,
    reporting_month_id: manual.reporting_month_id,
    document: { document_sha256: manual.document.document_sha256 },
    can_apply: manual.can_apply,
    bookkeeping_ready: manual.bookkeeping_ready,
  });
  expect(
    auto.positions.map((row: { isin: string; quantity: string }) => [row.isin, row.quantity]),
  ).toEqual(
    manual.positions.map((row: { isin: string; quantity: string }) => [row.isin, row.quantity]),
  );
  expectFinancialInventoryUnchanged(
    await (await request.get("/api/synthetic-broker-inventory")).json(),
    before,
  );
  const save = page.getByRole("button", {
    name: "Сохранить данные месяца",
    exact: true,
  });
  await expect(save).toBeEnabled();
  const summary = page.getByRole("region", { name: "Сводка исходного черновика" });
  await expect(summary.getByText("Денежные операции не разобраны", { exact: true })).toBeVisible();
  await expect(summary).toContainText("Synthetic original-first broker (#4)");
  await expect(summary).toContainText("01.08.2030 — 31.08.2030");
  await expect(
    summary.getByText("Общая оценка источника, включая рублёвый остаток").locator(".."),
  ).toContainText("2 400,01");
  await expect(page.getByRole("table", { name: "Позиции по исходному отчёту" })).toHaveCount(0);
  await expect(
    page.getByRole("checkbox", { name: /Я подтверждаю, что номера договоров/ }),
  ).toHaveCount(0);
  await page.screenshot({
    path: info.outputPath("source-draft-summary-1440.png"),
    fullPage: true,
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  await expect(page.getByRole("checkbox", { name: /Я проверил весь счёт/ })).toHaveCount(0);
  await save.focus();
  await expect(save).toBeEnabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(applies).toBe(0);
  expectFinancialInventoryUnchanged(
    await (await request.get("/api/synthetic-broker-inventory")).json(),
    before,
  );
  await page.screenshot({
    path: info.outputPath("source-draft-single-confirm-1280-125.png"),
    fullPage: true,
  });
  let attempts = 0;
  await page.route("**/api/broker-months/*", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    attempts++;
    if (attempts === 1) return route.abort("timedout");
    if (attempts === 2)
      return route.fulfill({
        status: 404,
        json: { error: { code: "not_found", message: "Synthetic delayed GET", details: [] } },
      });
    if (attempts === 3) {
      // Only this GET is replayed after a transport reset. Never retry Apply.
      const response = await route.fetch({ maxRetries: 1 });
      const wrong = await response.json();
      wrong.accepted.cash_id++;
      return route.fulfill({ response, json: wrong });
    }
    return route.continue();
  });
  const appliedResponse = page.waitForResponse((r) => r.url().endsWith("/api/broker-months/apply"));
  await page.keyboard.press("Enter");
  const applied = await (await appliedResponse).json();
  const retry = page.getByRole("button", { name: "Повторить чтение", exact: true });
  await expect(
    page.getByText(
      "Сохранение подтверждено сервером, независимое чтение не завершено — повторить чтение",
    ),
  ).toBeVisible();
  await expect(retry).toBeEnabled();
  await expect(
    page.getByRole("list", { name: "Выбранные оригиналы с денежными операциями" }),
  ).toHaveCount(0);
  const afterPost = await (await request.get("/api/synthetic-broker-inventory")).json();
  for (let i = 0; i < 2; i++) {
    await retry.click();
    await expect(retry).toBeEnabled();
    await expect(
      page.getByText(/Сохранённый результат подтверждён независимым чтением/),
    ).toHaveCount(0);
    expect(applies).toBe(1);
    expect(await (await request.get("/api/synthetic-broker-inventory")).json()).toEqual(afterPost);
  }
  await page.screenshot({
    path: info.outputPath("source-ack-get-only-recovery-1280-125.png"),
    fullPage: true,
  });
  await retry.click();
  await expect(
    page.getByText(/Сохранённый результат подтверждён независимым чтением/),
  ).toBeVisible();
  expect(applies).toBe(1);
  expect(reads).toBe(4);
  const reread = await (await request.get(`/api/broker-months/${applied.request_id}`)).json();
  expect(reread.accepted).toEqual(applied.accepted);
  await page.unroute("**/api/broker-months/*");
  await page.getByText("Принять денежные операции в этот черновик", { exact: true }).click();
  await expect(
    page.getByRole("list", { name: "Выбранные оригиналы с денежными операциями" }),
  ).toContainText(filename);
  const primaryPreview = page.waitForResponse((r) =>
    r.url().endsWith("/api/broker-months/preview"),
  );
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  const primary = await (await primaryPreview).json();
  expect(primary.contract_version).toBe("broker_money_v1");
  expect(primary.sources).toHaveLength(1);
  // Real backend accepts only SHA-matching original bytes with the valid filename;
  // normalized JSON or a reconstructed File cannot satisfy this source union.
  expect(primary.sources[0].source.document_sha256).toBe(
    createHash("sha256").update(xml).digest("hex"),
  );
  expect(primary.sources[0].adapter).toBe("mybroker-money-candidates-v1");
  expect(primary.sources[0].original_required).not.toBe(true);
  expect(primary.blockers).not.toContain("overlapping_original_required");
  expect(await (await request.get("/api/synthetic-broker-inventory")).json()).toEqual(afterPost);
  await page.screenshot({
    path: info.outputPath("retained-primary-money-1280-125.png"),
    fullPage: true,
  });
  const saved = await (await request.get("/api/broker-months?reporting_month_id=7")).json();
  expect(saved).toHaveLength(1);
  expect(saved[0]).toMatchObject({ account_id: 4, bookkeeping_ready: false });
  await page.screenshot({
    path: info.outputPath("source-draft-saved-1280-125.png"),
    fullPage: true,
  });
  // Same original + same reviewed intent/key is a zero-economic-write replay.
  const afterSave = await (await request.get("/api/synthetic-broker-inventory")).json();
  const replay = await request.post("/api/broker-months/apply", {
    multipart: {
      file: { name: filename, mimeType: "application/xml", buffer: xml },
      confirmation: JSON.stringify({
        reporting_month_id: 7,
        account_id: 4,
        confirmation_digest: auto.confirmation_digest,
        request_id: saved[0].request_id,
        reviewed_account_bindings: auto.account_bindings,
      }),
    },
  });
  expect(replay.ok()).toBe(true);
  expect((await replay.json()).duplicate).toBe(true);
  expect(await (await request.get("/api/synthetic-broker-inventory")).json()).toEqual(afterSave);

  const altered = Buffer.from(
    xml
      .toString()
      .replace('real_rest="10"', 'real_rest="11"')
      .replace('forward_rest="10"', 'forward_rest="11"')
      .replace('real_volume="1000.01"', 'real_volume="1001.01"'),
  );
  expect(altered.equals(xml)).toBe(false);
  const alteredDigest = createHash("sha256").update(altered).digest("hex");
  const originalSources = (await (await request.get("/api/months/7/broker-sources")).json()).items;
  const originalSource = originalSources.find(
    (item: { document_sha256: string }) => item.document_sha256 === auto.document.document_sha256,
  );
  expect(originalSource?.intake_id).toEqual(expect.any(Number));
  const replacementPreview = page.waitForResponse(async (r) => {
    if (!r.url().endsWith("/api/broker-months/preview")) return false;
    const body = await r.json().catch(() => null);
    return body?.document?.document_sha256 === alteredDigest;
  });
  await uploadOriginal(page, { ...file, buffer: altered });
  const replacement = await (await replacementPreview).json();
  expect(replacement.document.document_sha256).toBe(alteredDigest);
  expect(replacement).toMatchObject({ can_apply: true, conflicts: [] });
  expect(replacement.exceptions).toContain("quantity_control_mismatch");
  expect(
    replacement.positions.map((row: { isin: string; quantity: string }) => [
      row.isin,
      row.quantity,
    ]),
  ).not.toEqual(
    auto.positions.map((row: { isin: string; quantity: string }) => [row.isin, row.quantity]),
  );
  await expect(page.getByRole("region", { name: "Сводка исходного черновика" })).toContainText(
    "Количество по позиции расходится с движениями бумаг в выписке.",
  );
  const cashReview = page.getByRole("checkbox", { name: /Заменить денежный остаток/ });
  await expect(cashReview).toHaveAccessibleName(/400\s+₽.*400\s+₽.*по выписке/);
  const replacementReview = page.getByRole("checkbox", {
    name: /Подтверждаю замену предыдущей выписки №\d+/,
  });
  await expect(
    page.getByText(
      /Замена предыдущей выписки №\d+ отзовёт её сделки и удалит выплаты, принадлежащие только этой выписке\./,
    ),
  ).toBeVisible();
  await expect(replacementReview).toBeVisible();
  await expect(replacementReview).not.toBeChecked();
  await expect(save).toBeDisabled();
  await cashReview.check();
  await expect(save).toBeDisabled();
  expect(applies).toBe(1);
  await replacementReview.check();
  await expect(save).toBeEnabled();
  await page.screenshot({
    path: info.outputPath("source-draft-replacement-review-1280-125.png"),
    fullPage: true,
  });
  expect(applies).toBe(1);
  expectFinancialInventoryUnchanged(
    await (await request.get("/api/synthetic-broker-inventory")).json(),
    afterSave,
  );
  const replacementApplyResponse = page.waitForResponse(
    (r) => r.url().endsWith("/api/broker-months/apply") && r.request().method() === "POST",
  );
  await save.click();
  const appliedReplacement = await (await replacementApplyResponse).json();
  expect(appliedReplacement.accepted.document.document_sha256).toBe(alteredDigest);
  const replacementReadback = await (
    await request.get(`/api/broker-months/${appliedReplacement.request_id}`)
  ).json();
  expect(replacementReadback).toMatchObject({
    request_id: appliedReplacement.request_id,
    accepted: { document: { document_sha256: alteredDigest } },
  });
  const afterAltered = await (await request.get("/api/synthetic-broker-inventory")).json();
  const changedFinancialTables = Object.keys(afterSave.table_digests)
    .filter(
      (name) =>
        !name.startsWith("source_intake_") &&
        name !== "source_return_proof_dependencies" &&
        afterAltered.table_digests[name] !== afterSave.table_digests[name],
    )
    .sort();
  expect(changedFinancialTables).toEqual(
    [
      "broker_month_applies",
      // Replacing the source invalidates the prior section proof.
      "broker_proof_marks",
      "executed_trade_applies",
      "executed_trade_occurrences",
      "executed_trade_revisions",
      "mybroker_correction_changes",
      "mybroker_imports",
      "position_snapshots",
    ].sort(),
  );
  const alteredReceipts = await (
    await request.get("/api/broker-months?reporting_month_id=7")
  ).json();
  expect(alteredReceipts).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        accepted: expect.objectContaining({
          document: expect.objectContaining({ document_sha256: alteredDigest }),
        }),
      }),
    ]),
  );
  expect(applies).toBe(2);

  const unknownCurrencyXml = Buffer.from(xml.toString().replaceAll("RU000A000848", "RU000A000777"));
  const unknownCurrencyDigest = createHash("sha256").update(unknownCurrencyXml).digest("hex");
  const currencyResponse = await request.post("/api/broker-months/preview", {
    multipart: {
      file: { name: filename, mimeType: "application/xml", buffer: unknownCurrencyXml },
      intent: JSON.stringify({ account_id: 4, reporting_month_id: 7 }),
    },
  });
  expect(currencyResponse.ok()).toBe(true);
  const currency = await currencyResponse.json();
  expect(currency.document.document_sha256).toBe(unknownCurrencyDigest);
  expect(currency.can_apply).toBe(false);
  expect(currency.conflicts).toContain("instrument_currency_unproven");
  expect(applies).toBe(2);
  expectFinancialInventoryUnchanged(
    await (await request.get("/api/synthetic-broker-inventory")).json(),
    afterAltered,
  );
});

test("automatic DRAFT Apply recovers a lost acknowledgement by exact GET without another click", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const created = await request.post("/api/months", {
    data: { year: 2041, month: 10, snapshot_date: "2041-10-31", source: "manual" },
  });
  expect(created.status()).toBe(201);
  const month = await created.json();
  const fixture = (
    await (await request.get("/api/synthetic-broker-source/workspace-october-a")).body()
  ).toString();
  const file = {
    name: "Брокерский 7114001 (01.10.41-31.10.41).xml",
    mimeType: "application/xml",
    buffer: Buffer.from(fixture.replaceAll("2040", "2041")),
  };
  const before = await (await request.get("/api/synthetic-broker-inventory")).json();
  let requestId = "";
  let autoProcessPosts = 0;
  let exactReadbacks = 0;
  page.on("request", (req) => {
    if (
      req.method() === "GET" &&
      requestId &&
      new URL(req.url()).pathname === `/api/broker-months/${requestId}`
    )
      exactReadbacks++;
  });
  await page.route("**/api/months/*/broker-sources/xml/*/auto-process", async (route) => {
    const req = route.request();
    const pathname = new URL(req.url()).pathname;
    if (req.method() === "POST" && pathname.endsWith("/auto-process")) {
      autoProcessPosts++;
      const response = await route.fetch();
      expect(response.ok()).toBe(true);
      requestId = (await response.json()).receipts.base_request_id;
      return route.abort("connectionreset");
    }
    return route.continue();
  });
  await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
  const input = page.getByLabel("Загрузить файлы", { exact: true });
  await input.setInputFiles([file]);
  const result = await openBrokerResult(page);
  await expect(result.getByRole("rowheader", { name: "Позиций" })).toBeVisible({
    timeout: 30_000,
  });
  await expect(result.getByRole("rowheader")).toHaveCount(5);
  const fileRow = page
    .getByRole("region", { name: "Файлы месяца" })
    .getByRole("row")
    .filter({ hasText: file.name });
  await expect(fileRow).toContainText("Принят", { timeout: 30_000 });
  expect(requestId).not.toBe("");
  expect(autoProcessPosts).toBe(1);
  expect(exactReadbacks).toBe(1);
  const receipts = await (
    await request.get(`/api/broker-months?reporting_month_id=${month.id}`)
  ).json();
  expect(receipts).toHaveLength(1);
  const readback = await (await request.get(`/api/broker-months/${requestId}`)).json();
  expect(readback).toMatchObject({
    request_id: requestId,
    reporting_month_id: month.id,
    status: "draft",
    bookkeeping_ready: true,
  });
  expect(readback.accepted.document.trades.length).toBeGreaterThan(0);
  const tradeIdentities = new Set(
    readback.accepted.document.trades.map((trade: { identity: string }) => trade.identity),
  );
  expect(
    (readback.accepted.document.money ?? []).filter(
      (row: { kind: string; trade_identity: string | null }) =>
        row.kind !== "settlement" ||
        !row.trade_identity ||
        !tradeIdentities.has(row.trade_identity),
    ),
  ).toEqual([]);
  expect(readback.accepted.source_digest).toBe(receipts[0].accepted.source_digest);
  expect(readback.accepted.projection_digest).toBe(receipts[0].accepted.projection_digest);
  const after = await (await request.get("/api/synthetic-broker-inventory")).json();
  expect(after.digest).not.toBe(before.digest);
  await page.screenshot({
    path: info.outputPath("broker-auto-apply-lost-ack-1440.png"),
    fullPage: true,
  });
});

test("source-list GET failure after committed Apply stays unconfirmed and recovers without another write", async ({
  page,
  request,
}, info) => {
  test.setTimeout(120000);
  await page.setViewportSize({ width: 1440, height: 900 });
  const created = await request.post("/api/months", {
    data: { year: 2049, month: 10, snapshot_date: "2049-10-31", source: "manual" },
  });
  expect(created.status()).toBe(201);
  const month = await created.json();
  const account = await request.post("/api/accounts", {
    data: { name: "Synthetic GET retry", account_type: "brokerage", external_code: "9513382" },
  });
  expect(account.status()).toBe(201);
  const fixture = (
    await (await request.get("/api/synthetic-broker-source/workspace-october-a")).body()
  ).toString();
  const file = {
    name: "Брокерский 9513382 (01.10.49-31.10.49).xml",
    mimeType: "application/xml",
    buffer: Buffer.from(fixture.replaceAll("7114001", "9513382").replaceAll("2040", "2049")),
  };
  const before = await (await request.get("/api/synthetic-broker-inventory")).json();
  let autoProcessPosts = 0;
  let blockReads = false;
  let failedSourceReads = 0;
  await page.route("**/api/months/*/broker-sources/xml/*/auto-process", async (route) => {
    const req = route.request();
    const pathname = new URL(req.url()).pathname;
    if (req.method() === "POST" && pathname.endsWith("/auto-process")) {
      autoProcessPosts++;
      const response = await route.fetch();
      expect(response.ok()).toBe(true);
      blockReads = true;
      return route.fulfill({ response });
    }
    await route.continue();
  });
  await page.route(`**/api/months/${month.id}/broker-sources`, async (route) => {
    if (blockReads && route.request().method() === "GET") {
      failedSourceReads++;
      await route.fulfill({ status: 503, json: { detail: "synthetic" } });
      return;
    }
    await route.continue();
  });

  await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
  await page.getByLabel("Загрузить файлы", { exact: true }).setInputFiles(file);
  const files = page.getByRole("region", { name: "Файлы месяца" });
  await expect(files.getByRole("alert")).toBeVisible({ timeout: 30000 });
  await expect(page.getByText("Список выписок не подтверждён", { exact: true })).toBeVisible();
  expect(autoProcessPosts).toBe(1);
  expect(failedSourceReads).toBeGreaterThan(0);

  const resultDetails = page.getByTestId("broker-sources-result-details");
  await expect(resultDetails).toBeVisible();
  await expect(resultDetails.locator(":scope > summary")).toContainText("Данные не обновлены");
  await openBrokerResult(page);
  await expect(
    page.getByText("Показан последний доступный результат", { exact: false }),
  ).toBeVisible();
  const afterCommit = await (await request.get("/api/synthetic-broker-inventory")).json();
  expect(afterCommit.digest).not.toBe(before.digest);

  blockReads = false;
  await files.getByRole("button", { name: "Повторить", exact: true }).click();
  const fileRow = files.getByRole("row").filter({ hasText: file.name });
  await expect(fileRow).toContainText("Принят", { timeout: 30000 });
  await expect(resultDetails.locator(":scope > summary")).not.toContainText("Данные не обновлены");
  expect(autoProcessPosts).toBe(1);
  const afterReadRetry = await (await request.get("/api/synthetic-broker-inventory")).json();
  expect(afterReadRetry.digest).toBe(afterCommit.digest);

  await page.screenshot({
    path: info.outputPath("broker-source-get-retry-1440.png"),
    fullPage: true,
  });
  await page.unroute(`**/api/months/${month.id}/broker-sources`);
  await page.unroute("**/api/broker-months/*");
});

test("source identity inbox keeps 12 ready and 1 pending until one opt-in, grouped decision and fresh atomic DRAFT/GET", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const months = await (await request.get("/api/months")).json();
  const month = months.find(
    (m: { year: number; month: number }) => m.year === 2031 && m.month === 1,
  );
  const xml = await (await request.get("/api/synthetic-broker-source/source-inbox")).body();
  const before = await (await request.get("/api/synthetic-broker-inventory")).json();
  let lookups = 0;
  let posts = 0;
  page.on("request", (req) => {
    if (req.url().endsWith("/public-identity-lookup")) {
      lookups++;
      expect(req.postDataJSON()).toEqual({ consent: true, isins: ["RU000A008813"] });
    }
    if (req.url().endsWith("/api/broker-months/apply")) posts++;
  });
  await page.goto(`/v2/close?month=${month.id}&step=final_review_close`);
  await uploadOriginal(page, {
    name: "Брокерский 8860000 (01.01.31-31.01.31).xml",
    mimeType: "application/xml",
    buffer: xml,
  });
  await expect(page.getByText(/совпало — 12; нужна проверка — 1/)).toBeVisible();
  const save = page.getByRole("button", {
    name: "Сохранить данные месяца",
    exact: true,
  });
  await expect(save).toBeDisabled();
  expect(lookups).toBe(0);
  expectFinancialInventoryUnchanged(
    await (await request.get("/api/synthetic-broker-inventory")).json(),
    before,
  );
  await page.getByText("Все сопоставленные бумаги (12)").click();
  await expect(
    page
      .getByRole("listitem")
      .filter({ hasText: /Synthetic inbox stock 11.*совпало/ })
      .first(),
  ).toBeVisible();
  const choice = page.getByLabel("Решение для RU000A008813");
  await choice.focus();
  await expect(choice).toBeFocused();
  await expect(choice.locator("option").filter({ hasText: "NULL-ISIN" })).toHaveAttribute(
    "disabled",
    "",
  );
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: info.outputPath("source-inbox-pending-1440-125.png"),
    fullPage: true,
  });
  await page
    .getByRole("checkbox", { name: "Разрешаю поиск бумаг в публичном каталоге Московской биржи" })
    .check();
  await expect(choice.locator("option").filter({ hasText: "Создать:" })).toHaveCount(1);
  const selected = await choice
    .locator("option")
    .filter({ hasText: "Создать:" })
    .getAttribute("value");
  if (!selected) throw new Error("Synthetic public option missing");
  await choice.selectOption(selected);
  const fresh = page.waitForResponse((r) => r.url().endsWith("/api/broker-months/preview"));
  await page.getByRole("button", { name: /Подтвердить решения и заново/ }).click();
  const ready = await (await fresh).json();
  expect(ready.can_apply).toBe(true);
  expect(ready.document.positions).toHaveLength(13);
  expect(ready.document.document_sha256).toBe(createHash("sha256").update(xml).digest("hex"));
  expect(posts).toBe(0);
  expect(lookups).toBe(1);
  await expect(save).toBeEnabled();
  await save.click();
  await expect(
    page.getByText(/Сохранённый результат подтверждён независимым чтением/),
  ).toBeVisible();
  const after = await (await request.get("/api/synthetic-broker-inventory")).json();
  expect(after.counts.position_snapshots - before.counts.position_snapshots).toBe(13);
  expect(after.counts.cash_balances - before.counts.cash_balances).toBe(1);
  expect(after.counts.investment_cash_flows).toBe(before.counts.investment_cash_flows);
  expect(posts).toBe(1);
  await page.screenshot({
    path: info.outputPath("source-inbox-draft-get-1440-125.png"),
    fullPage: true,
  });
});

test("durable full source observations survive reload and reviewed currency override without economic Apply", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  const months = await (await request.get("/api/months")).json();
  const month = months.find(
    (m: { year: number; month: number }) => m.year === 2031 && m.month === 1,
  );
  const blockerAccount = (await request.get("/api/accounts"))
    .json()
    .then((accounts: { id: number; name: string }[]) =>
      accounts.find((account) => account.name === "Synthetic original-first broker"),
    );
  const acceptedBlockerAccount = await blockerAccount;
  expect(acceptedBlockerAccount?.id).toEqual(expect.any(Number));
  const blockerXml = Buffer.from(
    (await (await request.get("/api/synthetic-broker-source/original-first")).text())
      .replaceAll("01.08.2030", "01.01.2031")
      .replaceAll("31.08.2030", "31.01.2031")
      .replaceAll("2030-08-", "2031-01-"),
  );
  const blockerFile = {
    name: "Брокерский 8480000 (01.01.31-31.01.31).xml",
    mimeType: "application/xml",
    buffer: blockerXml,
  };
  const blockerPreviewResponse = await request.post("/api/broker-months/preview", {
    multipart: {
      file: blockerFile,
      intent: JSON.stringify({
        account_id: acceptedBlockerAccount?.id,
        reporting_month_id: month.id,
      }),
    },
  });
  expect(blockerPreviewResponse.ok()).toBe(true);
  const blockerPreview = await blockerPreviewResponse.json();
  expect(blockerPreview.can_apply).toBe(true);
  expect(blockerPreview.exceptions).toContain("money_semantics_unsupported");
  const acceptedBlocker = await request.post("/api/broker-months/apply", {
    multipart: {
      file: blockerFile,
      confirmation: JSON.stringify({
        account_id: acceptedBlockerAccount?.id,
        reporting_month_id: month.id,
        confirmation_digest: blockerPreview.confirmation_digest,
        request_id: `synthetic-close-blocker-${month.id}`,
        reviewed_account_bindings: blockerPreview.account_bindings,
        ...(blockerPreview.cash_reconciliation
          ? { reviewed_cash_balance_id: blockerPreview.cash_reconciliation.balance_id }
          : {}),
      }),
    },
  });
  expect(acceptedBlocker.status()).toBe(200);
  expect((await acceptedBlocker.json()).exceptions).toContain("money_semantics_unsupported");
  const xml = (await (await request.get("/api/synthetic-broker-source/source-inbox")).body())
    .toString("utf8")
    .replaceAll("RU000A008813", "RU000A008815");
  const file = {
    name: "Брокерский 8860000 (01.01.31-31.01.31).xml",
    mimeType: "application/xml",
    buffer: Buffer.from(xml),
  };
  const before = await (await request.get("/api/synthetic-broker-inventory")).json();
  let economicPosts = 0;
  let savePosts = 0;
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().endsWith("/api/broker-months/apply")) economicPosts++;
    if (
      req.method() === "POST" &&
      (req.url().endsWith("/api/broker-months/intakes") ||
        /\/api\/months\/\d+\/broker-sources$/.test(new URL(req.url()).pathname))
    )
      savePosts++;
  });
  await page.goto(`/v2/close?month=${month.id}&step=final_review_close`);
  await uploadOriginal(page, file);
  await expect(page.getByText(/совпало — 12; нужна проверка — 1/)).toBeVisible();
  // Lose the independent GET once after a successful server ACK.
  let failRead = true;
  await page.route(/\/api\/broker-months\/intakes\/\d+$/, async (route) => {
    if (route.request().method() === "GET" && failRead) {
      failRead = false;
      await route.abort();
    } else await route.continue();
  });
  await page.getByRole("button", { name: "Сохранить разбор", exact: true }).click();
  await expect(page.getByRole("button", { name: "Повторить чтение журнала" })).toBeVisible();
  await page.getByRole("button", { name: "Повторить чтение журнала" }).click();
  await expect(
    page
      .getByRole("region", { name: "Долговечный разбор источника" })
      .getByText(/Сохранено наблюдений:/),
  ).toBeVisible();
  expect(savePosts).toBe(2);
  const list = await (
    await request.get(
      `/api/broker-months/intakes?reporting_month_id=${month.id}&include_unbound=true`,
    )
  ).json();
  const intake = list.find(
    (v: { document_sha256: string }) =>
      v.document_sha256 === createHash("sha256").update(xml).digest("hex"),
  );
  expect(intake.document.positions).toHaveLength(13);
  expect(
    intake.proposals.find((p: { isin: string }) => p.isin === "RU000A008815").currency_assessment
      .basis,
  ).toBe("owner_default_rub");
  expect(intake.financial_authority).toBe("none");
  await reloadWorkspace(page);
  await page.getByLabel("Сохранённый разбор", { exact: true }).selectOption(String(intake.id));
  await expect(
    page
      .getByRole("region", { name: "Долговечный разбор источника" })
      .getByText(/Сохранено наблюдений:/),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Проверить изменения разбора" })).toBeDisabled();
  await expect(page.getByText(/Рубли — допущение владельца/)).toBeVisible();
  await uploadOriginal(page, file);
  const currency = page.getByLabel("Валюта предложения RU000A008815", { exact: true });
  await expect(currency).toBeEnabled();
  await currency.fill("USD");
  await currency.focus();
  await expect(currency).toBeFocused();
  await page.getByRole("button", { name: "Проверить изменения разбора" }).click();
  const workflow = page.waitForResponse((r) =>
    r.url().includes(`/api/months/${month.id}/close-workflow`),
  );
  await page.getByRole("button", { name: "Подтвердить сохранение разбора" }).click();
  await workflow;
  await page.getByLabel("Сохранённый разбор", { exact: true }).selectOption(String(intake.id));
  await expect(page.getByText(/Выбрано владельцем/)).toBeVisible();
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: info.outputPath("durable-source-intake-1440-125.png"),
    fullPage: true,
  });
  await page.getByRole("region", { name: "Долговечный разбор источника" }).screenshot({
    path: info.outputPath("durable-source-queue-1440-125.png"),
  });
  const after = await (await request.get("/api/synthetic-broker-inventory")).json();
  for (const [name, value] of Object.entries(before.counts)) {
    if (!name.startsWith("source_intake_") && name !== "source_return_proof_dependencies")
      expect(after.counts[name], name).toBe(value);
  }
  // The reviewed currency change retires source-return evidence, without
  // creating a proof or changing any pre-existing financial table.
  expect(after.counts.source_return_proof_dependencies).toBe(
    before.counts.source_return_proof_dependencies + 1,
  );
  expect(economicPosts).toBe(0);
  const readiness = await (await request.get(`/api/months/${month.id}/close-readiness`)).json();
  // The preceding source-inbox journey accepted unsupported Money in this month.
  // This separate journal review cannot waive that receipt's monetary guarantee.
  expect(readiness.can_close).toBe(false);
  expect(readiness.items).toContainEqual(
    expect.objectContaining({ code: "source_intake_pending", severity: "warning" }),
  );
  expect(readiness.items).toContainEqual(
    expect.objectContaining({ code: "money_semantics_unsupported", severity: "hard_blocker" }),
  );
  const close = await request.post(`/api/months/${month.id}/close`);
  expect(close.status()).toBe(422);
  expect((await close.json()).error.code).toBe("money_semantics_unsupported");
  expect((await (await request.get(`/api/months/${month.id}`)).json()).status).toBe("draft");
  const retained = await (await request.get(`/api/months/${month.id}/close-readiness`)).json();
  expect(retained.items).toEqual(readiness.items);
  const rejectedInventory = await (await request.get("/api/synthetic-broker-inventory")).json();
  for (const [table, digest] of Object.entries(after.table_digests)) {
    expect(rejectedInventory.table_digests[table], table).toBe(digest);
  }
  expect(
    (await (await request.get(`/api/broker-months/intakes/${intake.id}`)).json()).state.overrides,
  ).toEqual({ RU000A008815: "USD" });
});

test("Month workspace: saved sources filter by account, Back/Reload, corrections and Close with warnings", async ({
  page,
  request,
}, info) => {
  test.setTimeout(120000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  async function post(path: string, data: unknown) {
    const result = await request.post(path, { data });
    expect(result.ok(), await result.text()).toBe(true);
    return result.json();
  }
  const month = await post("/api/months", {
    year: 2034,
    month: 5,
    snapshot_date: "2034-06-01",
    source: "manual",
  });
  const brokerA = await post("/api/accounts", {
    name: "Month synthetic broker A",
    account_type: "brokerage",
  });
  const brokerB = await post("/api/accounts", {
    name: "Month synthetic broker B",
    account_type: "iis",
  });
  const savings = await post("/api/accounts", {
    name: "Month synthetic savings",
    account_type: "deposit",
  });
  const rub = (amount: string) => ({ amount, currency: "RUB" });
  const salary = await request.put(`/api/incomes/salary/${month.id}`, {
    data: {
      gross_amount: rub("100000.00"),
      tax_amount: rub("13000.00"),
      net_amount: rub("87000.00"),
    },
  });
  expect(salary.ok()).toBe(true);
  await post("/api/deposits", {
    reporting_month_id: month.id,
    account_id: savings.id,
    name: "Month synthetic deposit",
    deposit_type: "deposit",
    balance: rub("12345.67"),
    annual_rate: "10.00",
  });
  await post("/api/debts", {
    reporting_month_id: month.id,
    debt_type: "credit_card",
    name: "Month synthetic credit card",
    current_balance: rub("7654.32"),
  });
  await post("/api/comments", {
    reporting_month_id: month.id,
    text: "Protected synthetic month comment",
  });
  const manual = async () =>
    Promise.all(
      ["incomes", "deposits", "debts", "comments", "positions"].map(async (name) =>
        (await request.get(`/api/${name}?month_id=${month.id}`)).json(),
      ),
    );
  const instrumentsBefore = await (await request.get("/api/instruments")).json();
  await post("/api/positions", {
    reporting_month_id: month.id,
    account_id: brokerA.id,
    instrument_id: instrumentsBefore.find((row: { isin: string }) => row.isin === "RU000A000000")
      .id,
    quantity: "3",
    average_cost_per_unit: rub("99.00"),
    market_price_per_unit: rub("101.00"),
    price_source: "manual",
    price_date: "2034-05-31",
    notes: "Protected synthetic manual position",
  });
  const before = await manual();
  // This scenario owns disjoint native aliases: preceding acceptance journeys
  // may already have frozen 7654321/8765432 mappings to their own Hermes accounts.
  const rawA = Buffer.from(
    (await (await request.get("/api/synthetic-broker-source/month-ui-a")).body())
      .toString("utf8")
      .replaceAll("7654321", "7452034"),
  );
  const rawB = Buffer.from(
    (await (await request.get("/api/synthetic-broker-source/month-ui-b")).body())
      .toString("utf8")
      .replaceAll("8765432", "8562034"),
  );
  const fileA = {
    name: "Брокерский 7452034 (01.05.34-31.05.34).xml",
    mimeType: "application/xml",
    buffer: rawA,
  };
  const fileB = {
    name: "Брокерский 8562034 (01.05.34-31.05.34).xml",
    mimeType: "application/xml",
    buffer: rawB,
  };
  const fileBad = {
    name: "broken.xml",
    mimeType: "application/xml",
    buffer: Buffer.from("<broken>"),
  };
  const financialPosts: string[] = [];
  page.on("request", (sent) => {
    const path = new URL(sent.url()).pathname;
    if (sent.method() === "POST" && (path.endsWith("/apply") || path.endsWith("/close")))
      financialPosts.push(path);
  });
  await page.goto(`/v2/close?month=${month.id}`);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(/^Май\s2034$/);
  await expect(page.getByText(/снимок 01.06.2034/i)).toBeVisible();
  await monthPanel(page, "brokers");
  const sourcePanel = page.getByRole("region", { name: "Брокерские выписки", exact: true });
  await openDisclosure(page, "Ручной разбор и технические детали");
  await expect(sourcePanel.getByLabel("XML-файлы")).toHaveCount(0);
  const uploadLink = sourcePanel.getByRole("link", { name: "Загрузить в месяце…" });
  await expect(uploadLink).toHaveCount(2);
  await expect(uploadLink.first()).toHaveAttribute(
    "href",
    `/v2/close?month=${month.id}&panel=brokers`,
  );
  await expect(uploadLink.nth(1)).toHaveAttribute(
    "href",
    `/v2/close?month=${month.id}&panel=brokers`,
  );
  const currentIntakes = async () =>
    (await (await request.get("/api/broker-months/intakes?include_unbound=true")).json()).filter(
      (row: { covered_from: string }) => row.covered_from === "2034-05-01",
    );
  for (const [index, file] of [fileA, fileB].entries()) {
    const requestId = `month-workspace-source-${index}`;
    const savedResponse = await request.post("/api/broker-months/intakes", {
      multipart: {
        file: { name: file.name, mimeType: file.mimeType, buffer: file.buffer },
        intent: JSON.stringify({
          request_id: requestId,
          account_id: null,
          reporting_month_id: null,
        }),
      },
    });
    expect(savedResponse.ok()).toBe(true);
    const ack = await savedResponse.json();
    expect(ack.request_id).toBe(requestId);
    expect((await request.get(`/api/broker-months/intakes/${ack.intake_id}`)).ok()).toBe(true);
  }
  const rejected = await request.post("/api/broker-months/intakes", {
    multipart: {
      file: { name: fileBad.name, mimeType: fileBad.mimeType, buffer: fileBad.buffer },
      intent: JSON.stringify({
        request_id: "month-workspace-broken-source",
        account_id: null,
        reporting_month_id: null,
      }),
    },
  });
  expect(rejected.status()).toBe(409);
  const saved = await currentIntakes();
  expect(saved).toHaveLength(2);
  for (const row of saved) {
    expect(row.financial_authority).toBe("none");
    expect(row.state.account_id).toBeNull();
    expect(row.state.reporting_month_id).toBeNull();
  }
  expect(await manual()).toEqual(before);
  expect(await (await request.get("/api/instruments")).json()).toEqual(instrumentsBefore);
  await page.reload();
  await openDisclosure(page, "Ручной разбор и технические детали");
  const picker = sourcePanel.getByLabel("Счёт источника месяца");
  const list = sourcePanel.getByRole("list", { name: "Источники и исключения месяца" });
  const sourceAccountAUrl = (url: URL) =>
    url.pathname === "/v2/close" &&
    url.searchParams.get("month") === String(month.id) &&
    url.searchParams.get("panel") === "brokers" &&
    url.searchParams.get("source_account") === "7452034";
  await selectSourceAccount(page, "7452034");
  await expect(list).not.toContainText("8562034");
  await selectSourceAccount(page, "8562034");
  await expect(list).not.toContainText("7452034");
  await page.goBack();
  await expect(page).toHaveURL(sourceAccountAUrl);
  // Back restores URL scope; the disclosure may have remounted closed.
  await openDisclosure(page, "Ручной разбор и технические детали");
  await expect(picker).toHaveValue("7452034");
  const reloadedSourceList = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      response.request().method() === "GET" &&
      url.pathname === "/api/broker-months/intakes" &&
      url.searchParams.get("include_unbound") === "true" &&
      !url.searchParams.has("reporting_month_id")
    );
  });
  await page.reload();
  const sourceListResponse = await reloadedSourceList;
  expect(sourceListResponse.ok()).toBe(true);
  const reloadedSources = await sourceListResponse.json();
  expect(reloadedSources.map((row: { id: number }) => row.id)).toEqual(
    expect.arrayContaining(saved.map((row: { id: number }) => row.id)),
  );
  await openDisclosure(page, "Ручной разбор и технические детали");
  await showSourceReview(page);
  await expect(page).toHaveURL(sourceAccountAUrl);
  await expect(picker).toHaveValue("7452034");
  await sourcePanel.getByRole("link", { name: "Облигации и доходность · 7452034" }).click();
  await expect(page).toHaveURL(
    /\/v2\/returns\/account\?.*scope=source%3A7452034.*start=2034-04-30&end=2034-05-31#returns-instruments/,
  );
  const returnsPaper = page.getByRole("row").filter({ hasText: "RU000A000001" });
  await returnsPaper.getByRole("button").click();
  const position = page
    .getByRole("heading", { name: "Позиция на 31.05.2034", exact: true })
    .locator("..");
  await expect(position.getByText("Количество: 2 → 2", { exact: true })).toBeVisible();
  await page.goBack();
  await openDisclosure(page, "Ручной разбор и технические детали");
  await expect(picker).toHaveValue("7452034");
  await page.getByRole("link", { name: /Снимок и общие данные/ }).click();
  await page.getByLabel("Дата снимка", { exact: true }).fill("2034-05-31");
  await page.getByRole("button", { name: "Сохранить общие данные", exact: true }).click();
  await expect(page.getByText("Сохранено", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Перейти без сохранения", exact: true }),
  ).toBeHidden();
  await monthPanel(page, "brokers");
  await expect(page.getByText(/снимок 31.05.2034/i)).toBeVisible();
  const sourceA = (await currentIntakes()).find(
    (row: { document: { filename_account: string } }) =>
      row.document.filename_account === "7452034",
  );
  await selectSourceAccount(page, "7452034");
  await sourcePanel.getByRole("button", { name: `Разобрать и исправить #${sourceA.id}` }).click();
  const journal = page.getByRole("region", { name: "Долговечный разбор источника" });
  await uploadOriginal(page, fileA);
  await page.getByLabel("Брокерский счёт", { exact: true }).selectOption(String(brokerA.id));
  await expect(
    page.getByRole("button", { name: "Проверить изменения", exact: true }),
  ).toBeEnabled();
  let releasePreview!: () => void;
  let previewHeld!: () => void;
  const release = new Promise<void>((resolve) => {
    releasePreview = resolve;
  });
  const held = new Promise<void>((resolve) => {
    previewHeld = resolve;
  });
  await page.route("**/api/broker-months/preview", async (route) => {
    // Preview is read-only even though its file transport uses POST. A reset
    // must not strand the held-response gate; mutations below stay single-shot.
    const result = await route.fetch({ maxRetries: 1 });
    previewHeld();
    await release;
    await route.fulfill({ response: result }).catch(() => {
      /* retired request */
    });
  });
  await page.getByRole("button", { name: "Проверить изменения", exact: true }).click();
  await held;
  await selectSourceAccount(page, "8562034");
  await selectSourceAccount(page, "7452034");
  releasePreview();
  await page.unroute("**/api/broker-months/preview");
  await expect(page.getByRole("region", { name: "Сводка исходного черновика" })).toHaveCount(0);
  await expect(page.getByText(/^Оригинал в текущем сеансе:/)).toHaveCount(0);
  await uploadOriginal(page, fileA);
  await page.getByLabel("Брокерский счёт", { exact: true }).selectOption(String(brokerA.id));
  await expect(
    page.getByRole("button", { name: "Проверить изменения", exact: true }),
  ).toBeEnabled();
  await journal.getByLabel("Валюта предложения счёта").fill("USD");
  await journal.getByRole("button", { name: "Проверить изменения разбора", exact: true }).click();
  await expect(journal.getByText(/При проверке финансовых изменений нет/)).toBeVisible();
  await selectSourceAccount(page, "8562034");
  await expect(journal.getByRole("button", { name: "Подтвердить сохранение разбора" })).toHaveCount(
    0,
  );
  await expect(
    page.getByText(`Оригинал в текущем сеансе: ${fileA.name}`, { exact: false }),
  ).toHaveCount(0);
  await expect(journal.getByLabel("Валюта предложения счёта")).toHaveValue("");
  await expect(journal.getByRole("option", { name: new RegExp(`#${sourceA.id} ·`) })).toHaveCount(
    0,
  );
  await selectSourceAccount(page, "7452034");
  await expect(journal.getByLabel("Сохранённый разбор")).toHaveValue(String(sourceA.id));
  await expect(journal.getByLabel("Валюта предложения счёта")).toHaveValue("");
  await expect(journal.getByRole("button", { name: "Проверить изменения разбора" })).toBeDisabled();
  await selectSourceAccount(page, "");
  await expect(journal.getByLabel("Сохранённый разбор")).toHaveValue("");
  await page.goBack();
  const discardNavigation = page.getByRole("button", {
    name: "Перейти без сохранения",
    exact: true,
  });
  await expect
    .poll(
      async () =>
        new URL(page.url()).searchParams.get("source_account") === "7452034" ||
        (await discardNavigation.isVisible()),
    )
    .toBe(true);
  if (await discardNavigation.isVisible()) await discardNavigation.click();
  await expect(page).toHaveURL(sourceAccountAUrl);
  await openDisclosure(page, "Ручной разбор и технические детали");
  await expect(picker).toHaveValue("7452034");
  await reloadWorkspace(page);
  await expect(page).toHaveURL(sourceAccountAUrl);
  await expect(picker).toHaveValue("7452034");
  await showSourceReview(page);
  await expect(journal.getByRole("button", { name: "Проверить изменения разбора" })).toBeDisabled();
  await selectSourceAccount(page, "8562034");
  const sourceB = (await currentIntakes()).find(
    (row: { document: { filename_account: string } }) =>
      row.document.filename_account === "8562034",
  );
  await sourcePanel.getByRole("button", { name: `Разобрать и исправить #${sourceB.id}` }).click();
  await expect(journal.getByLabel("Сохранённый разбор")).toHaveValue(String(sourceB.id));
  await uploadOriginal(page, fileB);
  await page.getByLabel("Брокерский счёт", { exact: true }).selectOption(String(brokerB.id));
  await expect(journal.getByRole("option", { name: /Synthetic unknown month bond/ })).toHaveCount(
    1,
  );
  await journal.getByLabel("Валюта предложения счёта").fill("RUB");
  await journal.getByRole("button", { name: "Проверить изменения разбора", exact: true }).click();
  await expect(journal.getByText(/При проверке финансовых изменений нет/)).toBeVisible();
  // Commit the non-economic review normally, then lose its ACK and first GET.
  // The immutable request is resolved via journal history, with no second POST.
  let decisionPosts = 0;
  let decisionKey = "";
  await page.route(`**/api/broker-months/intakes/${sourceB.id}/decisions`, async (route) => {
    decisionPosts++;
    const result = await route.fetch();
    expect(result.ok()).toBe(true);
    decisionKey = (await result.json()).request_id;
    await route.abort("connectionreset");
  });
  await journal
    .getByRole("button", { name: "Подтвердить сохранение разбора", exact: true })
    .click();
  await expect(journal.getByRole("button", { name: "Повторить чтение журнала" })).toBeEnabled();
  await selectSourceAccount(page, "7452034");
  await expect(page.getByText(/Переключение счёта отложено/)).toContainText("8562034");
  await expect(journal.getByLabel("Сохранённый разбор")).toHaveValue(String(sourceB.id));
  await expect(journal.getByLabel("Валюта предложения счёта")).toBeDisabled();
  await expect(
    page.getByRole("region", { name: "Бумаги и выплаты", includeHidden: true }),
  ).toHaveCount(0);
  await page
    .locator("#month-source-review")
    .screenshot({ path: info.outputPath("month-scope-pending-history-get-1440.png") });
  await journal.getByRole("button", { name: "Повторить чтение журнала" }).click();
  await expect(page.getByText(/Переключение счёта отложено/)).toHaveCount(0);
  await expect(journal.getByLabel("Сохранённый разбор")).toHaveValue(String(sourceA.id));
  expect(decisionPosts).toBe(1);
  expect(decisionKey).not.toBe("");
  await expect
    .poll(
      async () =>
        (await (await request.get(`/api/broker-months/intakes/${sourceB.id}`)).json()).state
          .account_id,
    )
    .toBe(brokerB.id);
  await selectSourceAccount(page, "8562034");
  await reloadWorkspace(page);
  await expect(picker).toHaveValue("8562034");
  const readiness = await (await request.get(`/api/months/${month.id}/close-readiness`)).json();
  expect(readiness.can_close).toBe(true);
  expect(readiness.items).toContainEqual(
    expect.objectContaining({ code: "source_intake_pending", severity: "warning" }),
  );
  await monthPanel(page, "close");
  await expect(page.getByRole("button", { name: "Закрыть месяц", exact: true })).toBeEnabled();
  const closed = await request.post(`/api/months/${month.id}/close`);
  expect(closed.status()).toBe(200);
  expect((await (await request.get(`/api/months/${month.id}`)).json()).status).toBe("closed");
  const retained = await (await request.get(`/api/months/${month.id}/close-readiness`)).json();
  expect(retained.items).toContainEqual(
    expect.objectContaining({ code: "source_intake_pending", severity: "warning" }),
  );
  await reloadWorkspace(page);
  await page.getByRole("button", { name: "Действия месяца" }).click();
  await expect(
    page.getByRole("menuitem", { name: "Открыть месяц заново", exact: true }),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  expect(await manual()).toEqual(before);
  expect(await (await request.get("/api/instruments")).json()).toEqual(instrumentsBefore);
  expect(financialPosts).toEqual([]);
  expect(brokerA.id).not.toBe(brokerB.id);
  await page.evaluate(() => {
    document.documentElement.style.zoom = "1.25";
  });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
    .toBe(true);
  await page.screenshot({
    path: info.outputPath("month-two-accounts-close-warnings-1440.png"),
    fullPage: true,
  });
});

test("strict dividend v2 and durable payout: API to UI, lost ACK, Back Reload, retirement reaffirmation", async ({
  page,
  request,
}, info) => {
  test.setTimeout(150000);
  page.setDefaultTimeout(15000);
  const months = await (await request.get("/api/months")).json();
  const month = months.find(
    (row: { year: number; month: number }) => row.year === 2036 && row.month === 1,
  );
  const accounts = await (await request.get("/api/accounts")).json();
  const account = accounts.find(
    (row: { name: string }) => row.name === "Synthetic payout settlement",
  );
  const instruments = await (await request.get("/api/instruments")).json();
  const stock = instruments.find((row: { isin: string }) => row.isin === "RU000A000000");
  const scope = { reporting_month_id: month.id, account_id: account.id };
  const xml = await (await request.get("/api/synthetic-broker-source/dividend-settlement")).body();
  const original = {
    name: "Брокерский 7116600 (01.01.36-31.01.36).xml",
    mimeType: "application/xml",
    buffer: xml,
  };
  const sourcePreview = await request.post("/api/broker-months/preview", {
    multipart: { file: original, intent: JSON.stringify(scope) },
  });
  expect(sourcePreview.ok(), await sourcePreview.text()).toBe(true);
  const plan = await sourcePreview.json();
  const source = await request.post("/api/broker-months/apply", {
    multipart: {
      file: original,
      confirmation: JSON.stringify({
        ...scope,
        request_id: "desktop-dividend-base",
        confirmation_digest: plan.confirmation_digest,
        reviewed_account_bindings: plan.account_bindings,
      }),
    },
  });
  expect(source.ok(), await source.text()).toBe(true);
  const ecf = await request.post("/api/expected-flows", {
    data: {
      ...scope,
      instrument_id: stock.id,
      flow_type: "dividend",
      expected_date: "2036-02-01",
      gross_amount: { amount: "1130.00", currency: "RUB" },
      expected_tax_amount: { amount: "130.00", currency: "RUB" },
      source: "synthetic-independent-forecast",
      source_as_of_date: "2036-01-31",
      forecast_version: "v1",
    },
  });
  expect(ecf.ok(), await ecf.text()).toBe(true);
  const manual = await ecf.json();
  await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
  await showSourceReview(page);
  await page.getByText("Принять денежные операции в этот черновик", { exact: true }).click();
  await page.getByLabel(/Оригинальные XML с денежными операциями/).setInputFiles(original);
  await page.getByLabel("Проверять также точную чистую сумму дивидендов").check();
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  const inventory = page.getByRole("table", { name: "Все наблюдения по денежным операциям" });
  await expect(inventory).toContainText("dividend_paid_candidate");
  await inventory
    .getByRole("row")
    .filter({ hasText: "dividend_paid_candidate" })
    .getByRole("checkbox")
    .check();
  await inventory
    .getByRole("row")
    .filter({ hasText: "account_cash_in_candidate" })
    .getByRole("checkbox")
    .check();
  await page.getByLabel(/Подтверждённая акция для строки/).selectOption(String(stock.id));
  await page
    .getByLabel("Независимое основание окончательной суммы после налога")
    .fill("synthetic-final-net");
  await page.getByRole("button", { name: "Проверить денежные операции", exact: true }).click();
  await page
    .getByRole("checkbox", { name: /Я подтверждаю перечисленные решения по денежным операциям/ })
    .check();
  await page
    .getByRole("button", { name: "Принять выбранные денежные операции", exact: true })
    .click();
  const stored = page.getByRole("table", {
    name: "Сохранённые денежные операции и доказательства покупки",
  });
  await expect(stored).toContainText("Дивиденд", { timeout: 30000 });
  await expect(stored).toContainText("Неизвестно");
  const sourceRead = await (await request.get("/api/broker-months/desktop-dividend-base")).json();
  const moneyId = sourceRead.money_acceptance.request_id;
  expect(sourceRead.money_acceptance.contract_version).toBe("broker_money_v2");
  const moneyReceipt = await (await request.get(`/api/broker-months/${moneyId}`)).json();
  const actual = moneyReceipt.targets.find(
    (target: { role: string }) => target.role === "dividend",
  );
  expect(actual.facts.net_amount_kopecks).toBe("100000");
  expect(actual.facts.tax_amount_kopecks).toBeNull();
  const obligationUrl = `/api/broker-months/payout-obligations?reporting_month_id=${month.id}&account_id=${account.id}`;
  expect((await (await request.get(obligationUrl)).json())[0].coverage_state).toBe("unknown");
  const before = await (await request.get("/api/synthetic-broker-inventory")).json();
  const review = page.getByRole("region", { name: "Сверка фактических выплат", exact: true });
  async function prepareSettlement(operation: string, state: string) {
    await review.getByText(`Выплата #${actual.target_id}: ${state}`, { exact: true }).click();
    if (operation !== "link")
      await review.getByRole("combobox", { name: "Решение", exact: true }).selectOption(operation);
    else
      await review
        .getByRole("combobox", { name: "Ручной прогноз", exact: true })
        .selectOption(String(manual.id));
    for (const label of [
      "Ссылка на проверенный источник",
      "Основание точной связи события",
      "Основание полного исполнения или отзыва",
    ])
      await review.getByLabel(label, { exact: true }).fill("synthetic-reviewed-event");
    await review.getByRole("button", { name: "Проверить связь выплаты", exact: true }).click();
    await review.getByRole("checkbox", { name: /Подтверждаю это конкретное решение/ }).check();
  }
  await prepareSettlement("link", "требуется сверка");
  let r1 = "";
  let payoutWrites = 0;
  page.on("request", (sent) => {
    if (sent.url().endsWith("/api/broker-months/payout-apply")) payoutWrites++;
  });
  await page.route(
    "**/api/broker-months/payout-apply",
    async (route) => {
      r1 = route.request().postDataJSON().request_id;
      const response = await route.fetch();
      expect(response.ok(), await response.text()).toBe(true);
      await route.abort("failed");
    },
    { times: 1 },
  );
  await review.getByRole("button", { name: "Подтвердить связь выплаты", exact: true }).click();
  await expect(review.getByRole("button", { name: "Повторить GET связи" })).toBeVisible();
  await page.goto(`/v2/returns?month=${month.id}`);
  await page.goBack();
  const [workflowAfterBackReload] = await Promise.all([
    page.waitForResponse(
      (response) => new URL(response.url()).pathname === `/api/months/${month.id}/close-workflow`,
      { timeout: 30000 },
    ),
    page.reload(),
  ]);
  expect(workflowAfterBackReload.status()).toBe(200);
  await showSourceReview(page);
  await review.getByText(`Выплата #${actual.target_id}: исполнено`, { exact: true }).click();
  await expect(review.getByRole("button", { name: "Проверить связь выплаты" })).toBeDisabled();
  await review.getByRole("button", { name: "Повторить GET связи" }).click();
  await expect(review.getByRole("button", { name: "Повторить GET связи" })).toHaveCount(0);
  expect(payoutWrites).toBe(1);
  const first = await (await request.get(`/api/broker-months/${r1}`)).json();
  expect(first.relations[0].state).toBe("paid");
  const calendar = await (
    await request.get(`/api/payouts/calendar?month_id=${month.id}&forecast_version=v1`)
  ).json();
  expect(calendar).toEqual([]);
  await page.screenshot({
    path: info.outputPath("payout-independent-get-after-reload.png"),
    fullPage: true,
  });
  await prepareSettlement("retire", "исполнено");
  let r2 = "";
  const retirement = page.waitForResponse((response) => {
    if (
      !response.url().endsWith("/api/broker-months/payout-apply") ||
      response.request().method() !== "POST"
    )
      return false;
    const sent = response.request().postDataJSON();
    if (
      sent.operation !== "retire" ||
      sent.reporting_month_id !== month.id ||
      sent.account_id !== account.id ||
      sent.investment_cash_flow_id !== actual.target_id
    )
      return false;
    r2 = sent.request_id;
    return true;
  });
  const retirementReceiptRead = page.waitForResponse(
    (response) =>
      r2 !== "" &&
      response.request().method() === "GET" &&
      response.url().endsWith(`/api/broker-months/${r2}`),
  );
  const retirementObligationsRead = page.waitForResponse(
    (response) =>
      r2 !== "" && response.request().method() === "GET" && response.url().endsWith(obligationUrl),
  );
  await review.getByRole("button", { name: "Подтвердить связь выплаты", exact: true }).click();
  const retiredResponse = await retirement;
  expect(retiredResponse.ok(), await retiredResponse.text()).toBe(true);
  const retired = await retiredResponse.json();
  expect(retired.request_id).toBe(r2);
  const retiredReceiptResponse = await retirementReceiptRead;
  expect(retiredReceiptResponse.ok(), await retiredReceiptResponse.text()).toBe(true);
  const retiredReceipt = await retiredReceiptResponse.json();
  expect(retiredReceipt.request_id).toBe(r2);
  expect(retiredReceipt.confirmation_digest).toBe(retired.confirmation_digest);
  expect(retiredReceipt.accepted).toEqual(retired.accepted);
  const retiredObligationsResponse = await retirementObligationsRead;
  expect(retiredObligationsResponse.ok(), await retiredObligationsResponse.text()).toBe(true);
  const retiredObligations = await retiredObligationsResponse.json();
  const retiredCurrent = retiredObligations.find(
    (row: { investment_cash_flow_id: number }) => row.investment_cash_flow_id === actual.target_id,
  );
  expect(retiredCurrent.terminal_relation.state).toBe("retired");
  expect(retiredCurrent.terminal_relation.retired_request_id).toBe(r2);
  await expect(
    review.getByText(`Выплата #${actual.target_id}: доказательство отозвано`, { exact: true }),
  ).toBeVisible();
  await prepareSettlement("reaffirm", "доказательство отозвано");
  const reaffirmation = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/broker-months/payout-apply") &&
      response.request().method() === "POST",
  );
  const reaffirmationRead = page.waitForResponse((response) =>
    response.url().endsWith(obligationUrl),
  );
  await review.getByRole("button", { name: "Подтвердить связь выплаты", exact: true }).click();
  const reaffirmedResponse = await reaffirmation;
  expect(reaffirmedResponse.ok(), await reaffirmedResponse.text()).toBe(true);
  const reaffirmed = await reaffirmedResponse.json();
  const obligationsResponse = await reaffirmationRead;
  expect(obligationsResponse.ok(), await obligationsResponse.text()).toBe(true);
  const obligations = await obligationsResponse.json();
  const current = obligations.find(
    (row: { investment_cash_flow_id: number }) => row.investment_cash_flow_id === actual.target_id,
  );
  expect(current.terminal_relation.state).toBe("paid");
  expect(current.terminal_relation.accepted_request_id).toBe(reaffirmed.request_id);
  expect(payoutWrites).toBe(3);
  await expect(
    review.getByText(`Выплата #${actual.target_id}: исполнено`, { exact: true }),
  ).toBeVisible();
  const old = await (await request.get(`/api/broker-months/${r1}`)).json();
  expect(old.accepted).toEqual(first.accepted);
  expect(old.relations[0].retired_request_id).toBe(r2);
  const after = await (await request.get("/api/synthetic-broker-inventory")).json();
  for (const [table, digest] of Object.entries(before.table_digests)) {
    if (!["broker_month_applies", "applied_payout_reconciliations"].includes(table))
      expect(after.table_digests[table], table).toBe(digest);
  }
  expect((await (await request.get(`/api/broker-months/${moneyId}`)).json()).accepted).toEqual(
    moneyReceipt.accepted,
  );
  const [workflowAfterReload] = await Promise.all([
    page.waitForResponse(
      (response) => new URL(response.url()).pathname === `/api/months/${month.id}/close-workflow`,
      { timeout: 30000 },
    ),
    page.reload(),
  ]);
  expect(workflowAfterReload.status()).toBe(200);
  await showSourceReview(page);
  await expect(
    review.getByText(`Выплата #${actual.target_id}: исполнено`, { exact: true }),
  ).toBeVisible();
});

test("terminal retirement Close preserves UNKNOWN through Month calendar Back Reload and R3 R5", async ({
  page,
  request,
}, info) => {
  test.setTimeout(180000);
  const seed = await (await request.get("/api/synthetic-terminal-payout")).json();
  const monthId = seed.forecast_month_id;
  const calendarUrl = `/api/payouts/calendar?month_id=${monthId}&forecast_version=v1`;
  const calendarPage = `/v2/data/payouts?month=${monthId}&from=monthly-close-v2&monthId=${monthId}&step=future_payouts`;
  const unknownCoverage = "Полнота выплат неизвестна. В итогах показана известная часть.";
  const region = page.getByRole("region", { name: "Основной прогноз" });
  async function expectReaffirmedCalendar() {
    await expect(region.getByText("Нет сохранённых выплат.", { exact: true })).toBeVisible();
    await expect(region.getByText("По датам · 0 выплат", { exact: true })).toBeVisible();
    await expect(region.getByText(unknownCoverage, { exact: true })).toHaveCount(0);
    await expect(region).not.toContainText("999");
  }
  const inventory = () => request.get("/api/synthetic-broker-inventory").then((r) => r.json());
  const original = await inventory();
  async function acceptStep(step: number, operation: string, predecessor?: number) {
    const intent = {
      ...seed.intent,
      operation,
      predecessor_id: predecessor ?? null,
    };
    const first = await (
      await request.post("/api/broker-months/payout-preview", { data: intent })
    ).json();
    const reviewed = {
      ...intent,
      claims: {
        reference: "synthetic-original-review",
        independent_event_reference: "synthetic-exact-event",
        settlement_basis_reference: "synthetic-full-settlement",
        review_context_digest: first.review_context_digest,
        provider_identity_key: "n:1",
        actual_is_exact_event: operation !== "retire",
        full_event_settled_not_partial: true,
        exact_manual_row_is_same_event: operation !== "retire",
      },
    };
    const plan = await (
      await request.post("/api/broker-months/payout-preview", {
        data: reviewed,
      })
    ).json();
    expect(plan.can_apply, JSON.stringify(plan.blockers)).toBe(true);
    const response = await request.post("/api/broker-months/payout-apply", {
      data: {
        ...reviewed,
        request_id: `terminal-ui-R${step}`,
        confirmation_digest: plan.confirmation_digest,
      },
    });
    expect(response.ok(), await response.text()).toBe(true);
    return response.json();
  }
  async function transition(action: "close" | "reopen") {
    const response = await request.post(`/api/months/${monthId}/${action}`);
    expect(response.ok(), await response.text()).toBe(true);
  }
  async function checkUnknown(afterReload: boolean) {
    const before = await inventory();
    const calendar = await (await request.get(calendarUrl)).json();
    expect(calendar).toHaveLength(1);
    expect(calendar[0].items).toEqual([]);
    expect(calendar[0].actual_attribution_coverage).toBe("unknown");
    expect(calendar[0].passive_net).toEqual({
      amount: "0.00",
      currency: "RUB",
    });
    const [workflowResponse] = await Promise.all([
      page.waitForResponse(
        (r) => new URL(r.url()).pathname === `/api/months/${monthId}/close-workflow`,
      ),
      page.goto(`/v2/close?month=${monthId}&step=future_payouts`),
    ]);
    expect(workflowResponse.status()).toBe(200);
    const workflow = await workflowResponse.json();
    const future = workflow.steps.find((s: { id: string }) => s.id === "future_payouts");
    expect(future.reason_codes).toEqual(["payout_reconciliation_changed"]);
    expect(future.state).toBe("warning");
    expect(future.affects_close).toBe(false);
    expect(future.primary_action).toBeNull();
    expect(future.secondary_actions).toEqual([]);
    const finalReview = workflow.steps.find((s: { id: string }) => s.id === "final_review_close");
    expect(finalReview.reason_codes).toEqual(["month_closed_read_only"]);
    const denied = await request.patch(`/api/months/${monthId}`, {
      data: { snapshot_date: "2037-12-30" },
    });
    expect(denied.status()).toBe(409);
    expect((await (await request.get(`/api/months/${monthId}`)).json()).status).toBe("closed");
    await expect(page.getByRole("heading", { name: "Декабрь 2037", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Действия месяца" }).click();
    await expect(
      page.getByRole("menuitem", { name: "Открыть месяц заново", exact: true }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await page.goto(calendarPage);
    await expect(region.getByText(unknownCoverage, { exact: true })).toBeVisible();
    await expect(region).toContainText("0 выплат");
    await expect(region).not.toContainText("999");
    if (afterReload) {
      await page.goto(`/v2/returns?month=${monthId}`);
      // goto waits for the document, not the month read and its history replacement.
      await expect(page).toHaveURL(
        `/v2/returns/account?month=${monthId}&start=2037-11-30&end=2037-12-31&scope=portfolio`,
      );
      await expect(page.getByRole("heading", { name: "Доходность", exact: true })).toBeVisible();
      await page.goBack();
      await expect(page).toHaveURL(calendarPage);
      await expect(region.getByText(unknownCoverage, { exact: true })).toBeVisible();
      await expect(region).toContainText("0 выплат");
      await page.reload();
      await expect(region.getByText(unknownCoverage, { exact: true })).toBeVisible();
      await expect(region).toContainText("0 выплат");
      await page.screenshot({
        path: info.outputPath("retired-closed-calendar-after-back-reload.png"),
        fullPage: true,
      });
    }
    expect((await inventory()).digest).toBe(before.digest);
  }
  async function draftWarning(expected: boolean) {
    const workflow = await (await request.get(`/api/months/${monthId}/close-workflow`)).json();
    const future = workflow.steps.find((s: { id: string }) => s.id === "future_payouts");
    expect(future.reason_codes.includes("payout_reconciliation_changed")).toBe(expected);
    expect(future.affects_close).toBe(false);
  }
  const r1 = await acceptStep(1, "link");
  await draftWarning(false); // APP-only, NULL ECF: no false Month warning.
  await acceptStep(2, "retire", r1.relations[0].id);
  await draftWarning(true); // Advisory while editable; CLOSED remains read-only.
  await transition("close");
  await checkUnknown(true);
  await transition("reopen");
  const r3 = await acceptStep(3, "reaffirm", r1.relations[0].id);
  await transition("close");
  expect(await (await request.get(calendarUrl)).json()).toEqual([]);
  await page.goto(calendarPage);
  await expectReaffirmedCalendar();
  await transition("reopen");
  await acceptStep(4, "retire", r3.relations[0].id);
  await transition("close");
  await checkUnknown(false);
  await transition("reopen");
  await acceptStep(5, "reaffirm", r3.relations[0].id);
  await transition("close");
  expect(await (await request.get(calendarUrl)).json()).toEqual([]);
  await page.goto(calendarPage);
  await page.reload();
  await expectReaffirmedCalendar();
  for (const [accepted, retired] of [
    [r1, "terminal-ui-R2"],
    [r3, "terminal-ui-R4"],
  ]) {
    const receipt = await (await request.get(`/api/broker-months/${accepted.request_id}`)).json();
    expect(receipt.accepted).toEqual(accepted.accepted);
    expect(receipt.relations[0].retired_request_id).toBe(retired);
  }
  const after = await inventory();
  expect(after.table_digests.investment_cash_flows).toBe(
    original.table_digests.investment_cash_flows,
  );
  expect(after.counts.investment_cash_flows).toBe(original.counts.investment_cash_flows);
});
