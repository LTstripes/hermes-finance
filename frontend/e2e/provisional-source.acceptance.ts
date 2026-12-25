import { createHash } from "node:crypto";
import fs from "node:fs/promises";
import { expect, test } from "@playwright/test";

test("synthetic zero-metadata desktop: unbound intake → 211 RUB / 2.01%", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  const errors: string[] = [];
  const metadataRequests: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (requestEvent) => {
    const path = new URL(requestEvent.url()).pathname;
    if (
      path === "/api/accounts" ||
      path === "/api/months" ||
      path.startsWith("/api/broker-months/preview") ||
      path.startsWith("/api/broker-months/apply")
    )
      metadataRequests.push(path);
  });

  const raw = await (await request.get("/api/synthetic-provisional-original")).body();
  const stateBefore = await (await request.get("/api/synthetic-provisional-state")).json();
  expect(stateBefore).toEqual({
    Account: 0,
    BrokerIdentityMapping: 0,
    BrokerMonthApply: 0,
    CashBalance: 0,
    Instrument: 0,
    MyBrokerImport: 0,
    PositionSnapshot: 0,
    ReportingMonth: 0,
  });
  const intakes = await (
    await request.get("/api/broker-months/intakes?include_unbound=true")
  ).json();
  expect(intakes).toHaveLength(1);
  const intake = intakes[0];
  expect(intake.state.account_id).toBeNull();
  expect(intake.state.reporting_month_id).toBeNull();

  // Backend v2 remains additive while the existing desktop retains its frozen UI.
  const instrumentResponse = await request.get(
    "/api/source-returns/instruments?source_account=1234567",
  );
  expect(instrumentResponse.status()).toBe(200);
  expect(instrumentResponse.headers()["cache-control"]).toBe("no-store");
  const instrumentReturns = await instrumentResponse.json();
  expect(instrumentReturns.financial_authority).toBe("none");
  expect(instrumentReturns.instruments.length).toBeGreaterThan(0);
  for (const instrument of instrumentReturns.instruments) {
    expect(instrument.analysis.contract_version).toBe("instrument_return_v2");
    expect(instrument.analysis.modified_dietz.method).toBe("modified_dietz");
    expect(instrument.analysis.events.length).toBeGreaterThan(0);
    expect(instrument.all_time.return_percent).toBeNull();
  }

  await page.goto("/v2/data/source-intake");
  await expect(page.getByRole("heading", { name: "Разбор источника" })).toBeVisible();
  await expect(
    page.getByText(/Новые выписки загружай в разделе брокерских выписок месяца/),
  ).toBeVisible();
  const picker = page.getByLabel("Сохранённый разбор");
  await picker.selectOption(String(intake.id));
  await expect(page.getByText(/без привязки к счёту или месяцу/)).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "наблюдений:" })).toBeVisible();

  const panel = page.getByRole("region", {
    name: "Предварительная доходность по выписке",
  });
  await page.getByLabel("Точный оригинал XML").setInputFiles({
    name: "Брокерский 1234567 (01.04.30-30.04.30).xml",
    mimeType: "application/xml",
    buffer: raw,
  });
  const pending = page.waitForResponse((response) =>
    response.url().endsWith("/broker-statement-provisional/context"),
  );
  await panel.getByRole("button", { name: "Рассчитать наблюдаемые величины" }).click();
  const context = await (await pending).json();
  expect(context.scope).toBe("native_source");
  expect(context.account_id).toBeNull();
  expect(context.financial_authority).toBe("none");
  expect(context.journal.binding).toBe("unbound");
  expect(context.hard_blockers).toEqual([]);
  expect(context.observed.total_opening_kopecks).toBe("1000000");
  expect(context.observed.total_closing_kopecks).toBe("1121100");
  await expect(panel.getByText(/Счёт для расчёта:.*по выписке/)).toBeVisible();
  await expect(panel.getByText(/Изменение стоимости по отчёту брокера: 1.211,00/)).toBeVisible();

  await panel.getByRole("button", { name: "Рассчитать предварительный сценарий" }).click();
  await expect(panel.getByText("Выбери все необходимые допущения и режим графика.")).toBeVisible();
  for (const requirement of context.required_assumptions)
    await panel
      .getByLabel(requirement.requirement_id, { exact: true })
      .selectOption(requirement.choices[0]);
  await panel.getByLabel("Режим графика", { exact: true }).selectOption("dated");
  const evaluated = page.waitForResponse((response) =>
    response.url().endsWith("/broker-statement-provisional/evaluate"),
  );
  await panel.getByRole("button", { name: "Рассчитать предварительный сценарий" }).click();
  const result = await (await evaluated).json();
  expect(result.scope).toBe("native_source");
  expect(result.account_id).toBeNull();
  expect(result.scenario_result_kopecks).toBe("21100");
  await expect(panel.getByText(/2,01% · за фактический период, не аннулизировано/)).toBeVisible();
  await expect(
    panel.getByText(/Сценарный результат после выбранных внешних движений: 211,00/),
  ).toBeVisible();
  await panel.screenshot({ path: info.outputPath("synthetic-provisional-1440.png") });
  await page.screenshot({
    path: info.outputPath("synthetic-provisional-combined-1440.png"),
    fullPage: true,
  });

  const download = page.waitForEvent("download");
  await panel.getByRole("button", { name: "Экспорт предварительного расчёта JSON" }).click();
  const path = await (await download).path();
  expect(JSON.parse(await fs.readFile(path, "utf8"))).toEqual(result);

  const stateAfter = await (await request.get("/api/synthetic-provisional-state")).json();
  expect(stateAfter).toEqual(stateBefore);
  const after = await (await request.get(`/api/broker-months/intakes/${intake.id}`)).json();
  expect(after.head_seq).toBe(intake.head_seq);
  expect(after.history).toEqual(intake.history);
  expect(metadataRequests).toEqual([]);
  expect(errors).toEqual([]);
});

test("browser-imported historical XMLs survive reload without a financial Apply", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const source = await (await request.get("/api/synthetic-provisional-original")).text();
  const first = source.replace(">", ' synthetic_revision="935-b2">');
  const account = /acc_code="([^"]+)"/.exec(first)?.[1];
  if (!account) throw new Error("Synthetic account missing from fixture");
  const second = first.replaceAll(account, "7654321");
  const originals = [
    { name: "renamed.xml", mimeType: "application/xml", buffer: Buffer.from(first) },
    {
      name: "Брокерский 7654321 (01.04.30-30.04.30).xml",
      mimeType: "application/xml",
      buffer: Buffer.from(second),
    },
  ];
  const expectedDigests = originals.map((file) =>
    createHash("sha256").update(file.buffer).digest("hex"),
  );
  const monthPosts: string[] = [];
  const uploadPosts: string[] = [];
  let applyPosts = 0;
  page.on("request", (requestEvent) => {
    if (requestEvent.method() !== "POST") return;
    const path = new URL(requestEvent.url()).pathname;
    if (path === "/api/months") monthPosts.push(path);
    if (/^\/api\/months\/\d+\/broker-sources$/.test(path)) uploadPosts.push(path);
    if (path === "/api/broker-months/apply") applyPosts++;
  });
  await page.goto("/v2/data/months");
  await page.getByRole("button", { name: "Создать другой период" }).click();
  const createForm = page.getByRole("region", { name: "Создание месяца" });
  await createForm.getByLabel("Целевой год").fill("2030");
  await createForm.getByLabel("Целевой месяц").selectOption("4");
  const monthCreated = page.waitForResponse(
    (response) => response.url().endsWith("/api/months") && response.request().method() === "POST",
  );
  await createForm.getByRole("button", { name: "Создать месяц", exact: true }).click();
  expect((await monthCreated).status()).toBe(201);
  await expect(
    page.getByRole("status").filter({ hasText: "Черновик Апрель 2030 подтверждён" }),
  ).toBeVisible();
  const month = (await (await request.get("/api/months")).json()).find(
    (row: { year: number; month: number }) => row.year === 2030 && row.month === 4,
  );
  expect(month).toBeTruthy();
  const stateBefore = await (await request.get("/api/synthetic-provisional-state")).json();
  const intakesBefore = await (
    await request.get("/api/broker-months/intakes?include_unbound=true")
  ).json();
  const priorIds = new Set(intakesBefore.map((row: { id: number }) => row.id));
  await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
  const uploaded = page.waitForResponse(
    (response) =>
      response.url().endsWith(`/api/months/${month.id}/broker-sources`) &&
      response.request().method() === "POST",
  );
  const input = page.getByLabel("Загрузить файлы", { exact: true });
  await expect(input).toBeEnabled();
  await input.setInputFiles(originals);
  const uploadResponse = await uploaded;
  expect(uploadResponse.status()).toBe(200);
  const uploadAck = await uploadResponse.json();
  expect(uploadAck.reporting_month_id).toBe(month.id);
  expect(uploadAck.results).toHaveLength(2);
  expect(uploadAck.results.map((row: { error: unknown }) => row.error)).toEqual([null, null]);
  const uploadedIntakeIds = uploadAck.results.map(
    (row: { item: { intake_id: number } }) => row.item.intake_id,
  );
  expect(new Set(uploadedIntakeIds).size).toBe(2);
  await expect(page.getByText("renamed.xml", { exact: true })).toBeVisible();
  await expect(page.getByText(originals[1].name, { exact: true })).toBeVisible();
  await expect(page.getByText("Проверяем файлы…", { exact: true })).toHaveCount(0);
  // The upload indicator clears before the navigation guard finishes history.back().
  // Reload only after that navigation settles, as in the month workspace journey.
  await expect
    .poll(() => page.evaluate(() => window.history.state?.monthNavigationGuard), {
      timeout: 30_000,
    })
    .toBeUndefined();
  await page.reload();
  await expect(page.getByText("renamed.xml", { exact: true })).toBeVisible();
  await expect(page.getByText(originals[1].name, { exact: true })).toBeVisible();

  const intakes = await (
    await request.get("/api/broker-months/intakes?include_unbound=true")
  ).json();
  const newIntakes = intakes.filter((row: { id: number }) => !priorIds.has(row.id));
  expect(newIntakes).toHaveLength(2);
  expect(
    new Set(
      newIntakes.map(
        (row: { document: { document_sha256: string } }) => row.document.document_sha256,
      ),
    ),
  ).toEqual(new Set(expectedDigests));
  const inferred = intakes.find((row: { document: { warnings?: string[] } }) =>
    row.document.warnings?.includes("period_inferred_from_content"),
  );
  expect(inferred).toBeTruthy();
  expect(inferred.id).toBe(uploadedIntakeIds[0]);
  expect(
    intakes.some(
      (row: { document: { filename_account: string } }) =>
        row.document.filename_account === "7654321",
    ),
  ).toBeTruthy();
  expect(monthPosts).toEqual(["/api/months"]);
  expect(uploadPosts).toEqual([`/api/months/${month.id}/broker-sources`]);
  expect(applyPosts).toBe(0);
  await page.goto("/v2/data/source-intake");
  await expect(
    page.getByText(/Новые выписки загружай в разделе брокерских выписок месяца/),
  ).toBeVisible();
  await expect(page.getByLabel("XML-файлы", { exact: true })).toHaveCount(0);
  await page.getByLabel("Сохранённый разбор").selectOption(String(inferred.id));
  await expect(page.getByRole("status").filter({ hasText: "наблюдений:" })).toBeVisible();
  await page.getByLabel("Точный оригинал XML").setInputFiles({
    name: "renamed.xml",
    mimeType: "application/xml",
    buffer: Buffer.from(first),
  });
  const panel = page.getByRole("region", { name: "Предварительная доходность по выписке" });
  const pending = page.waitForResponse((response) =>
    response.url().endsWith("/broker-statement-provisional/context"),
  );
  await panel.getByRole("button", { name: "Рассчитать наблюдаемые величины" }).click();
  const context = await (await pending).json();
  expect(context.hard_blockers).toContain("source_period_inferred");
  expect(context.observed.total_opening_kopecks).toBeNull();
  expect(context.observed.total_closing_kopecks).toBeNull();
  await expect(panel.getByText("source_period_inferred", { exact: true })).toBeVisible();
  await expect(
    panel.getByRole("button", { name: "Рассчитать предварительный сценарий" }),
  ).toBeDisabled();
  await panel.screenshot({ path: info.outputPath("renamed-period-blocked-1440.png") });
  expect(await (await request.get("/api/synthetic-provisional-state")).json()).toEqual(stateBefore);
  expect(uploadPosts).toEqual([`/api/months/${month.id}/broker-sources`]);
  expect(applyPosts).toBe(0);
  expect(errors).toEqual([]);
});
