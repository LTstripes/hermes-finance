import { expect, type Page, test } from "@playwright/test";

test("one selection processes two XML accounts and reconciles the investment PDF without more clicks", async ({
  page,
  request,
}, info) => {
  test.setTimeout(120000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  const created = await request.post("/api/months", {
    data: { year: 2040, month: 10, snapshot_date: "2040-10-31", source: "manual" },
  });
  expect(created.status()).toBe(201);
  const month = await created.json();
  const files = await Promise.all([
    ...["a", "b"].map(async (suffix, index) => ({
      name: `Брокерский 731317${index + 1} (01.10.40-31.10.40).xml`,
      mimeType: "application/xml",
      buffer: await (
        await request.get(`/api/synthetic-broker-source/issue1317-october-${suffix}`)
      ).body(),
    })),
    (async () => ({
      name: "Инвестиционный отчёт 2040-10.pdf",
      mimeType: "application/pdf",
      buffer: await (await request.get("/api/synthetic-broker-source/issue1317-investment")).body(),
    }))(),
  ]);
  const sourcesUrl = `/api/months/${month.id}/broker-sources`;
  const inventoryUrl = "/api/synthetic-broker-inventory";
  const before = await (await request.get(inventoryUrl)).json();
  const writes: string[] = [];
  page.on("request", (requestEvent) => {
    if (requestEvent.method() === "POST") {
      const path = new URL(requestEvent.url()).pathname;
      if (
        (path.startsWith("/api/months/") &&
          (path.endsWith("/broker-sources") || path.endsWith("/auto-process"))) ||
        path.startsWith("/api/broker-months") ||
        path.startsWith("/api/source-returns/")
      )
        writes.push(path);
    }
  });
  await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
  await expect(page.getByRole("status")).toContainText("Пока ничего не загружено");
  await expect(page.getByRole("region", { name: "Файлы месяца" })).toHaveCount(0);
  await fits(page);
  await page.screenshot({
    path: info.outputPath("broker-empty-1440.png"),
    fullPage: true,
  });
  await page.setViewportSize({ width: 1920, height: 1000 });
  await fits(page);
  await page.screenshot({
    path: info.outputPath("broker-empty-1920.png"),
    fullPage: true,
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  const input = page.getByLabel("Загрузить файлы", { exact: true });
  await expect(input).toBeEnabled();
  await input.setInputFiles(files);
  const resultDetails = page.getByTestId("broker-sources-result-details");
  await expect(resultDetails).toBeVisible({ timeout: 30_000 });
  await expect(resultDetails).not.toHaveAttribute("open");
  const technicalDetails = page.getByTestId("broker-sources-technical-details");
  await expect(technicalDetails).not.toHaveAttribute("open");
  const filesTable = page.getByRole("region", { name: "Файлы месяца" });
  await expect(filesTable.locator("tbody tr")).toHaveCount(3);
  await expect(filesTable.getByRole("heading", { name: "Загруженные файлы · 3" })).toBeVisible();
  await expect(filesTable).toContainText("сделки: 1");
  await expect(filesTable).not.toContainText("1 сделок");
  const pdfRow = filesTable.getByRole("row").filter({ hasText: "Инвестиционный отчёт" });
  await expect(pdfRow.locator("strong")).toHaveText("Инвестиционный отчёт");
  await expect(resultDetails.locator(":scope > summary")).toContainText(
    "Счета: 2 · позиций: 4 · сделок: 2 · выплат: 0",
  );
  await expect(
    page.getByRole("status").filter({ hasText: "Все выписки приняты, вопросов нет" }),
  ).toBeVisible();
  await fits(page);
  await page.screenshot({
    path: info.outputPath("broker-filled-collapsed-1440.png"),
    fullPage: true,
  });
  await page.setViewportSize({ width: 1920, height: 1000 });
  await fits(page);
  await page.screenshot({
    path: info.outputPath("broker-filled-collapsed-1920.png"),
    fullPage: true,
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  const result = await openBrokerResult(page);
  await expect(result.getByRole("rowheader", { name: "Позиций" })).toBeVisible({ timeout: 30_000 });
  await expect(result.getByRole("rowheader")).toHaveCount(5);
  await expect(result.getByRole("rowheader", { name: "Выплаты" })).toBeVisible();
  await expect(result.getByRole("rowheader", { name: "Пополнения" })).toBeVisible();
  const payoutReconciliation = page.getByRole("region", { name: "Сверка выплат" });
  await expect(payoutReconciliation).toContainText(
    /\d+ из \d+ совпали|Выплат для сверки в PDF не найдено/,
  );
  expect(writes.filter((path) => path.endsWith("/broker-sources"))).toHaveLength(1);
  expect(writes.filter((path) => path.endsWith("/auto-process"))).toHaveLength(2);
  expect(writes.filter((path) => path.endsWith("/apply"))).toHaveLength(0);
  await fits(page);
  await page.screenshot({
    path: info.outputPath("broker-single-selection-1440.png"),
    fullPage: true,
  });

  const receipts = await (
    await request.get(`/api/broker-months?reporting_month_id=${month.id}`)
  ).json();
  expect(receipts).toHaveLength(2);
  expect(receipts.map((row: { status: string }) => row.status)).toEqual(["draft", "draft"]);
  expect(receipts.every((row: { bookkeeping_ready: boolean }) => row.bookkeeping_ready)).toBe(true);
  for (const receipt of receipts) {
    const read = await (await request.get(`/api/broker-months/${receipt.request_id}`)).json();
    expect(read).toMatchObject({
      request_id: receipt.request_id,
      reporting_month_id: month.id,
      account_id: receipt.account_id,
      status: "draft",
      accepted: { document: { document_sha256: receipt.accepted.document.document_sha256 } },
    });
    expect(read.accepted.source_digest).toBe(receipt.accepted.source_digest);
    expect(read.accepted.projection_digest).toBe(receipt.accepted.projection_digest);
    expect(read.accepted.document.trades.length).toBeGreaterThan(0);
  }
  const sources = await (await request.get(sourcesUrl)).json();
  expect(
    sources.items.filter((item: { kind: string }) => item.kind === "mybroker_xml"),
  ).toHaveLength(2);
  const after = await (await request.get(inventoryUrl)).json();
  expect(after.digest).not.toBe(before.digest);

  const confirmations = () =>
    writes.filter((path) => path.endsWith("/investment-reports/confirm")).length;
  expect(confirmations()).toBe(1);
  const refresh = page.getByRole("button", { name: "Обновить", exact: true });
  await expect(refresh).toBeEnabled();
  await input.setInputFiles([...files.slice(0, 2), { ...files[2], name: "Копия отчёта.pdf" }]);
  await expect(pdfRow).toContainText("Использована ранее сохранённая сверка PDF", {
    timeout: 30000,
  });
  await expect(filesTable.locator("tbody tr")).toHaveCount(3);
  expect(confirmations()).toBe(1);
  await fits(page);
  await expect(refresh).toBeEnabled();
  await page.reload();
  await expect(page.getByRole("region", { name: "Файлы месяца" }).locator("tbody tr")).toHaveCount(
    3,
  );
  await expect(pdfRow).not.toContainText("Использована ранее сохранённая сверка PDF");
  expect(confirmations()).toBe(1);
});

test("accepted XML can be replaced and deleted from the month file list", async ({
  page,
  request,
}) => {
  test.setTimeout(120000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  const year = 2046;
  const created = await request.post("/api/months", {
    data: { year, month: 10, snapshot_date: `${year}-10-31`, source: "manual" },
  });
  expect(created.status()).toBe(201);
  const month = await created.json();
  const alias = "9713171";
  const accountResponse = await request.post("/api/accounts", {
    data: {
      name: "Synthetic replacement account",
      account_type: "brokerage",
      external_code: alias,
    },
  });
  expect(accountResponse.status()).toBe(201);
  const account = await accountResponse.json();
  const sourceResponse = await request.get("/api/synthetic-broker-source/issue1317-october-a");
  expect(sourceResponse.ok()).toBe(true);
  const originalXml = (await sourceResponse.text())
    .replaceAll("7313171", alias)
    .replaceAll("2040", String(year));
  const originalFile = {
    name: `Брокерский ${alias} (01.10.${String(year).slice(-2)}-31.10.${String(year).slice(-2)}).xml`,
    mimeType: "application/xml",
    buffer: Buffer.from(originalXml),
  };
  const identityPreviewResponse = await request.post("/api/broker-months/preview", {
    multipart: {
      file: originalFile,
      intent: JSON.stringify({ reporting_month_id: month.id, account_id: account.id }),
    },
  });
  expect(identityPreviewResponse.ok()).toBe(true);
  const identityPreview = await identityPreviewResponse.json();
  for (const { identity } of identityPreview.account_aliases) {
    const bound = await request.post("/api/broker-identity-mappings", {
      data: {
        provider: "alfa_mybroker",
        subject_kind: "account",
        provider_identity: identity,
        hermes_target_id: account.id,
      },
    });
    expect(bound.status()).toBe(200);
  }
  await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
  const input = page.getByLabel("Загрузить файлы", { exact: true });
  await expect(input).toBeEnabled();
  await input.setInputFiles(originalFile);

  const result = await openBrokerResult(page);
  await expect(result.getByRole("rowheader", { name: "Позиций" })).toBeVisible({
    timeout: 30_000,
  });
  const payoutRow = result.getByRole("rowheader", { name: "Выплаты" }).locator("..");
  await expect(payoutRow).toContainText("0");
  await expect(payoutRow).not.toContainText("0 записано");
  const filesTable = page.getByRole("region", { name: "Файлы месяца" });
  const originalRow = filesTable.getByRole("row").filter({ hasText: originalFile.name });
  await expect(originalRow).toContainText("Принят");
  await expect(filesTable.locator("tbody tr")).toHaveCount(1);
  const sourcesUrl = `/api/months/${month.id}/broker-sources`;
  const originalSources = await (await request.get(sourcesUrl)).json();
  expect(originalSources.items).toHaveLength(1);
  const originalSource = originalSources.items[0];

  // Change the original bytes while preserving the same exact financial value.
  // Replacing an accepted source requires an explicit month review because
  // Apply withdraws the prior intake's deals and exclusively owned payouts.
  const correctedXml = originalXml.replace('real_rest="10"', 'real_rest="10.00"');
  expect(correctedXml).not.toBe(originalXml);
  const correctedFile = {
    name: `Брокерский ${alias} (01.10.${String(year).slice(-2)}-31.10.${String(year).slice(-2)}) (1).xml`,
    mimeType: "application/xml",
    buffer: Buffer.from(correctedXml),
  };
  await input.setInputFiles(correctedFile);
  const correctedRow = filesTable.getByRole("row").filter({ hasText: correctedFile.name });
  await expect(correctedRow).toContainText("Нужна проверка", { timeout: 30_000 });
  await expect(correctedRow).toContainText(
    /перед заменой выписки №\d+ нужно проверить и подтвердить замену/,
  );
  const correctedSources = await (await request.get(sourcesUrl)).json();
  expect(correctedSources.items).toHaveLength(2);
  const pendingReplacementSource = correctedSources.items.find(
    (item: { filename: string; intake_id: number | null; document_sha256: string }) =>
      item.filename === correctedFile.name &&
      item.document_sha256 !== originalSource.document_sha256,
  );
  expect(pendingReplacementSource?.intake_id).toEqual(expect.any(Number));
  expect(pendingReplacementSource?.document_sha256).not.toBe(originalSource.document_sha256);

  await openDisclosure(page, "Ручной разбор и технические детали");
  await page
    .getByRole("button", {
      name: `Разобрать и исправить #${pendingReplacementSource.intake_id}`,
    })
    .click();
  const replacementPreviewResponse = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/broker-months/preview") &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Проверить изменения", exact: true }).click();
  expect((await replacementPreviewResponse).ok()).toBe(true);
  const replacementConfirmation = page.getByRole("checkbox", {
    name: `Подтверждаю замену предыдущей выписки №${originalSource.intake_id}.`,
  });
  const accountConfirmation = page.getByRole("checkbox", {
    name: /Я подтверждаю, что номера договоров в таблице относятся к выбранному счёту\./,
  });
  const cashConfirmation = page.getByRole("checkbox", { name: /Заменить денежный остаток/ });
  const saveMonth = page.getByRole("button", { name: "Сохранить данные месяца" });
  await expect(replacementConfirmation).not.toBeChecked();
  await expect(saveMonth).toBeDisabled();
  if (await accountConfirmation.count()) await accountConfirmation.check();
  if (await cashConfirmation.count()) await cashConfirmation.check();
  await expect(saveMonth).toBeDisabled();
  await replacementConfirmation.check();
  await expect(saveMonth).toBeEnabled();
  const replacementApplyResponse = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/broker-months/apply") && response.request().method() === "POST",
  );
  await saveMonth.click();
  const appliedReplacement = await (await replacementApplyResponse).json();
  expect(appliedReplacement.accepted).toMatchObject({
    replaced_source_intake_id: originalSource.intake_id,
    document: { document_sha256: pendingReplacementSource.document_sha256 },
  });
  await expect(filesTable.locator("tbody tr")).toHaveCount(1);
  const acceptedSources = await (await request.get(sourcesUrl)).json();
  expect(acceptedSources.items).toHaveLength(1);
  expect(acceptedSources.items[0].intake_id).not.toBe(originalSource.intake_id);
  expect(acceptedSources.items[0].document_sha256).toBe(pendingReplacementSource.document_sha256);
  const receipts = await (
    await request.get(`/api/broker-months?reporting_month_id=${month.id}`)
  ).json();
  expect(receipts).toHaveLength(2);
  const replacementReceipt = receipts.find(
    (receipt: { accepted?: { document?: { document_sha256?: string } } }) =>
      receipt.accepted?.document?.document_sha256 === pendingReplacementSource.document_sha256,
  );
  expect(replacementReceipt).toBeDefined();
  const replacementRead = await (
    await request.get(`/api/broker-months/${replacementReceipt.request_id}`)
  ).json();
  expect(replacementRead.accepted).toMatchObject({
    replaced_source_intake_id: originalSource.intake_id,
    document: { document_sha256: pendingReplacementSource.document_sha256 },
  });

  const deleteButton = correctedRow.getByRole("button", { name: "Удалить файл" });
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();
  const confirmation = page.getByRole("alertdialog", { name: "Удалить сохранённый файл?" });
  await expect(confirmation).toContainText(
    "Ручные и разделяемые позиции, остатки и операции останутся на месте.",
  );
  await confirmation.getByRole("button", { name: "Удалить файл" }).click();
  await expect(filesTable).toHaveCount(0, { timeout: 30_000 });
  const deletedSources = await (await request.get(sourcesUrl)).json();
  expect(
    deletedSources.items.filter((item: { kind: string }) => item.kind === "mybroker_xml"),
  ).toHaveLength(0);
});

test("one clean Preview cannot assign a first-seen contract without account evidence", async ({
  page,
  request,
}) => {
  test.setTimeout(90000);
  const year = 2043;
  const created = await request.post("/api/months", {
    data: { year, month: 10, snapshot_date: `${year}-10-31`, source: "manual" },
  });
  expect(created.status()).toBe(201);
  const month = await created.json();
  let createdAccountId: number | null = null;
  try {
    const accountResponse = await request.post("/api/accounts", {
      data: { name: "Synthetic unanchored broker", account_type: "brokerage" },
    });
    expect(accountResponse.status()).toBe(201);
    const account = await accountResponse.json();
    createdAccountId = account.id;
    const source = await (
      await request.get("/api/synthetic-broker-source/issue1317-october-a")
    ).text();
    const alias = "9513171";
    const xml = source.replaceAll("7313171", alias).replaceAll("2040", String(year));
    const file = {
      name: `Брокерский ${alias} (01.10.43-31.10.43).xml`,
      mimeType: "application/xml",
      buffer: Buffer.from(xml),
    };
    const previewResponse = await request.post("/api/broker-months/preview", {
      multipart: {
        file,
        intent: JSON.stringify({ reporting_month_id: month.id, account_id: account.id }),
      },
    });
    expect(previewResponse.ok()).toBe(true);
    const preview = await previewResponse.json();
    expect(preview.can_apply).toBe(true);
    expect(preview.account_aliases).toContainEqual(
      expect.objectContaining({ identity: alias, action: "stage_create", hermes_id: account.id }),
    );

    const writes: string[] = [];
    page.on("request", (sent) => {
      if (sent.method() === "POST") writes.push(new URL(sent.url()).pathname);
    });
    await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
    await expect(page.getByLabel("Загрузить файлы", { exact: true })).toBeEnabled();
    await page.getByLabel("Загрузить файлы", { exact: true }).setInputFiles(file);
    const fileRow = page
      .getByRole("region", { name: "Файлы месяца" })
      .getByRole("row")
      .filter({ hasText: file.name });
    await expect(fileRow).toContainText("Нужна проверка");
    await expect(fileRow).toContainText(
      "Оригинал сохранён; точный идентификатор не определяет счёт однозначно.",
    );
    const mapAccount = fileRow.getByRole("button", { name: "Сопоставить счёт" });
    await expect(mapAccount).toBeVisible();
    await expect(page.getByRole("region", { name: "Требуется решение" })).toHaveCount(0);
    await mapAccount.click();
    await expect(page.getByLabel("Брокерский счёт", { exact: true })).toBeVisible();
    expect(writes.filter((path) => path.endsWith("/broker-months/preview"))).toHaveLength(0);
    expect(writes.filter((path) => path.endsWith("/broker-months/apply"))).toHaveLength(0);
    expect(
      await (await request.get(`/api/broker-months?reporting_month_id=${month.id}`)).json(),
    ).toEqual([]);
    const mappings = await (
      await request.get("/api/broker-identity-mappings?provider=alfa_mybroker")
    ).json();
    expect(
      mappings.filter((row: { subject_kind: string }) => row.subject_kind === "account"),
    ).not.toContainEqual(expect.objectContaining({ provider_identity: alias }));
  } finally {
    if (createdAccountId !== null) await request.delete(`/api/accounts/${createdAccountId}`);
  }
});

test("an exact native account code enables one-action acceptance of a first-seen alias", async ({
  page,
  request,
}) => {
  test.setTimeout(90_000);
  const year = 2044;
  const created = await request.post("/api/months", {
    data: { year, month: 10, snapshot_date: `${year}-10-31`, source: "manual" },
  });
  expect(created.status()).toBe(201);
  const month = await created.json();
  const alias = "9613171";
  const accountResponse = await request.post("/api/accounts", {
    data: {
      name: "Synthetic exact-code broker",
      account_type: "brokerage",
      external_code: alias,
    },
  });
  expect(accountResponse.status()).toBe(201);
  const account = await accountResponse.json();
  const source = await (
    await request.get("/api/synthetic-broker-source/issue1317-october-a")
  ).text();
  const file = {
    name: `Брокерский ${alias} (01.10.44-31.10.44).xml`,
    mimeType: "application/xml",
    buffer: Buffer.from(source.replaceAll("7313171", alias).replaceAll("2040", String(year))),
  };
  const previewResponse = await request.post("/api/broker-months/preview", {
    multipart: {
      file,
      intent: JSON.stringify({ reporting_month_id: month.id, account_id: account.id }),
    },
  });
  expect(previewResponse.ok()).toBe(true);
  expect((await previewResponse.json()).can_apply).toBe(true);
  const writes: string[] = [];
  page.on("request", (sent) => {
    if (sent.method() === "POST") writes.push(new URL(sent.url()).pathname);
  });
  await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
  const input = page.getByLabel("Загрузить файлы", { exact: true });
  await expect(input).toBeEnabled();
  await input.setInputFiles(file);
  const result = await openBrokerResult(page);
  await expect(result.getByRole("rowheader", { name: "Позиций" })).toBeVisible({
    timeout: 30_000,
  });
  await expect(result.getByRole("rowheader")).toHaveCount(5);
  await expect(page.getByRole("region", { name: "Файлы месяца" }).locator("tbody tr")).toHaveCount(
    1,
  );
  expect(writes.filter((path) => path.endsWith("/auto-process"))).toHaveLength(1);
  expect(writes.filter((path) => path.endsWith("/broker-months/apply"))).toHaveLength(0);
  const batches = await (
    await request.get(`/api/broker-months?reporting_month_id=${month.id}`)
  ).json();
  expect(batches).toHaveLength(1);
  expect(batches[0]).toMatchObject({ account_id: account.id, status: "draft" });
  expect(batches[0].accepted.document.document_sha256).toEqual(expect.any(String));
});

test("one selection applies two XML files and an exact depository payout PDF", async ({
  page,
  request,
}, info) => {
  test.setTimeout(120000);
  const created = await request.post("/api/months", {
    data: { year: 2042, month: 10, snapshot_date: "2042-10-31", source: "manual" },
  });
  expect(created.status()).toBe(201);
  const month = await created.json();
  const accounts = await (await request.get("/api/accounts")).json();
  const brokerA = accounts.find((account: { name: string }) => account.name === "Synthetic broker");
  const brokerB = accounts.find(
    (account: { name: string }) => account.name === "Synthetic structural broker",
  );
  expect(brokerA?.id).toEqual(expect.any(Number));
  expect(brokerB?.id).toEqual(expect.any(Number));
  for (const [providerIdentity, target] of [
    ["7413171", brokerA],
    ["7413172", brokerB],
  ] as const) {
    const bound = await request.post("/api/broker-identity-mappings", {
      data: {
        provider: "alfa_mybroker",
        subject_kind: "account",
        provider_identity: providerIdentity,
        hermes_target_id: target.id,
      },
    });
    expect(bound.status()).toBe(200);
  }
  const [sourceA, sourceB, pdf] = await Promise.all([
    request.get("/api/synthetic-broker-source/issue1317-october-a"),
    request.get("/api/synthetic-broker-source/issue1317-october-b"),
    request.get("/api/synthetic-broker-source/issue1317-depository"),
  ]);
  const files = [
    {
      name: "Брокерский 7413171 (01.10.42-31.10.42).xml",
      mimeType: "application/xml",
      buffer: Buffer.from(
        (await sourceA.body())
          .toString("utf8")
          .replaceAll("7313171", "7413171")
          .replaceAll("2040", "2042"),
      ),
    },
    {
      name: "Брокерский 7413172 (01.10.42-31.10.42).xml",
      mimeType: "application/xml",
      buffer: Buffer.from(
        (await sourceB.body())
          .toString("utf8")
          .replaceAll("7313172", "7413172")
          .replaceAll("2040", "2042"),
      ),
    },
    {
      name: "Выплаты депозитария 2042-10.pdf",
      mimeType: "application/pdf",
      buffer: await pdf.body(),
    },
  ];
  // Bind the depositor report's own exact native account reference. The
  // statement parser can normalize it independently of the XML account alias;
  // the automatic route must use this persisted crosswalk instead of guessing.
  const pdfInspection = await request.post("/api/statement-import/inspect", {
    multipart: {
      document: {
        name: files[2].name,
        mimeType: files[2].mimeType,
        buffer: files[2].buffer,
      },
    },
  });
  expect(pdfInspection.ok()).toBe(true);
  const pdfIdentity = (await pdfInspection.json()).rows[0].provider_account_ref as string;
  expect(pdfIdentity).toBeTruthy();
  if (pdfIdentity !== "7413171") {
    const bound = await request.post("/api/broker-identity-mappings", {
      data: {
        provider: "alfa_mybroker",
        subject_kind: "account",
        provider_identity: pdfIdentity,
        hermes_target_id: brokerA.id,
      },
    });
    expect(bound.status()).toBe(200);
  }
  const writes: string[] = [];
  let statementApplyAckDropped = false;
  page.on("request", (sent) => {
    if (sent.method() !== "POST") return;
    const path = new URL(sent.url()).pathname;
    if (
      path.endsWith("/broker-sources") ||
      path.endsWith("/statement-import/apply") ||
      path.startsWith("/api/broker-months/")
    )
      writes.push(path);
  });
  await page.route("**/api/statement-import/apply", async (route) => {
    const response = await route.fetch();
    if (!statementApplyAckDropped) {
      statementApplyAckDropped = true;
      await route.abort("failed");
      return;
    }
    await route.fulfill({ response });
  });
  await page.goto(`/v2/close?month=${month.id}&panel=brokers`);
  const input = page.getByLabel("Загрузить файлы", { exact: true });
  await expect(input).toBeEnabled();
  await input.setInputFiles(files);
  const result = await openBrokerResult(page);
  await expect(result).toBeVisible({ timeout: 30000 });
  await expect(result.getByRole("rowheader", { name: "Позиций" })).toBeVisible({
    timeout: 30000,
  });
  expect(statementApplyAckDropped).toBe(true);
  await expect(result.getByRole("rowheader")).toHaveCount(5);
  expect(writes.filter((path) => path.endsWith("/broker-sources"))).toHaveLength(1);
  expect(writes.filter((path) => path.endsWith("/statement-import/apply"))).toHaveLength(1);
  const sources = await (await request.get(`/api/months/${month.id}/broker-sources`)).json();
  const savedPdf = sources.items.find((item: { kind: string }) => item.kind === "income_pdf");
  expect(savedPdf).toMatchObject({
    state: "financial_data_accepted",
    accepted_count: 1,
    row_count: 1,
    filename: files[2].name,
  });
  const currentFiles = page.getByRole("region", { name: "Файлы месяца" });
  await expect(currentFiles).toContainText(files[0].name);
  await expect(currentFiles).toContainText(files[1].name);
  await expect(currentFiles).toContainText(files[2].name);
  await expect(currentFiles.locator("tbody tr")).toHaveCount(3);
  const flows = await (await request.get(`/api/investment-flows?month_id=${month.id}`)).json();
  expect(flows).toHaveLength(1);
  expect(flows[0]).toMatchObject({
    flow_type: "coupon",
    net_amount: { amount: "87.00", currency: "RUB" },
  });
  expect(flows[0].statement_link).toMatchObject({ status: "active" });

  // The import result can appear while the final reads still guard navigation.
  await expect(page.getByRole("button", { name: "Обновить", exact: true })).toBeEnabled();
  await page.reload();
  const persistedFiles = page.getByRole("region", { name: "Файлы месяца" });
  await expect(persistedFiles).toContainText(files[0].name);
  await expect(persistedFiles).toContainText(files[1].name);
  await expect(persistedFiles).toContainText(files[2].name);
  await expect(persistedFiles.locator("tbody tr")).toHaveCount(3);
  for (const width of [1280, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.screenshot({
      path: info.outputPath(`synthetic-broker-import-${width}.png`),
      fullPage: true,
    });
  }
  const writesBeforeRepeat = writes.length;
  await input.setInputFiles(files);
  await expect(persistedFiles.locator("tbody tr")).toHaveCount(3, { timeout: 30000 });
  expect(writes.slice(writesBeforeRepeat).filter((path) => path.endsWith("/apply"))).toHaveLength(
    0,
  );
  expect((await request.get(`/api/investment-flows?month_id=${month.id}`)).ok()).toBe(true);
  expect(
    await (await request.get(`/api/investment-flows?month_id=${month.id}`)).json(),
  ).toHaveLength(1);
});

async function openBrokerResult(page: Page) {
  const details = page.getByTestId("broker-sources-result-details");
  await expect(details).toBeVisible({ timeout: 30_000 });
  const summary = details.locator(":scope > summary");
  if (!(await details.evaluate((element) => (element as HTMLDetailsElement).open)))
    await summary.click();
  return page.getByRole("region", { name: "Результат" });
}

async function openDisclosure(page: Page, name: string) {
  const summary =
    name === "Ручной разбор и технические детали"
      ? page.getByTestId("broker-sources-technical-details").locator(":scope > summary")
      : page.getByText(name, { exact: true });
  await expect(summary).toBeVisible();
  if (!(await summary.evaluate((element) => element.closest("details")?.open)))
    await summary.click();
  await expect(summary.locator("..")).toHaveAttribute("open", "");
}

async function uploadMonthFiles(
  page: Page,
  files: { name: string; mimeType: string; buffer: Buffer }[],
) {
  const uploaded = page.waitForResponse(
    (response) =>
      /\/api\/months\/\d+\/broker-sources$/.test(new URL(response.url()).pathname) &&
      response.request().method() === "POST",
  );
  const input = page.getByLabel("Загрузить файлы", { exact: true });
  await expect(input).toBeEnabled();
  await input.setInputFiles(files);
  const response = await uploaded;
  expect(response.ok()).toBe(true);
  const ack = await response.json();
  expect(ack.financial_effects).toBe(0);
  expect(ack.results).toHaveLength(files.length);
  await expect(input).toBeEnabled();
  await expect(page.getByText("Проверяем сохранённые файлы…", { exact: true })).toHaveCount(0);
  return ack;
}

async function tile(page: Page, name: string | RegExp) {
  await page
    .getByRole("navigation", { name: "Разделы месяца" })
    .getByRole("link", { name })
    .click();
  await expect(page.locator("#month-work-area")).toBeVisible();
  await expect(page.locator("#month-work-area")).toHaveCount(1);
}

async function fits(page: Page) {
  const overflow = await page.evaluate(() => ({
    page: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
    tables: [...document.querySelectorAll<HTMLElement>(".month-deposits-table")].map((table) => ({
      width: table.scrollWidth,
      available: table.parentElement?.clientWidth ?? 0,
    })),
  }));
  expect(overflow.page).toBe(false);
  for (const table of overflow.tables) expect(table.width).toBeLessThanOrEqual(table.available + 1);
}

test("Owner October workspace: one area, two XML accounts auto-apply and Close ACK recovery", async ({
  page,
  request,
}, info) => {
  test.setTimeout(120000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto("/v2/data/months");
  await page.getByRole("button", { name: "Создать другой период" }).click();
  await page.getByLabel("Целевой год").fill("2040");
  await page.getByLabel("Целевой месяц").selectOption("10");
  await page.getByRole("button", { name: "Создать месяц", exact: true }).click();
  const row = page
    .getByRole("row")
    .filter({ has: page.getByText("Октябрь 2040", { exact: true }) });
  const open = row.getByRole("link", { name: "Открыть", exact: true });
  await expect(open).toBeVisible();
  const href = await open.getAttribute("href");
  const id = new URL(href ?? "", "http://fixture").searchParams.get("month");
  expect(id).toBeTruthy();
  await expect(page.getByRole("link", { name: "Проверить и закрыть" })).toHaveCount(0);
  await row.getByRole("button", { name: /Действия месяца/ }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("menuitem", { name: "Копировать", exact: true })).toBeFocused();
  await page.keyboard.press("Escape");
  await open.click();
  await expect(page.getByRole("navigation", { name: "Разделы месяца" })).toBeVisible();
  await expect(page.locator("#month-work-area")).toHaveCount(0);
  await expect(page.getByLabel("Загрузить файлы", { exact: true })).toHaveCount(0);
  await page.screenshot({ path: info.outputPath("october-entry.png"), fullPage: true });

  await tile(page, /Зарплата и другие доходы/);
  await page.getByLabel("Зарплата до вычета налогов", { exact: true }).fill("100000");
  await page.getByLabel("Фактическая зарплата после налогов", { exact: true }).fill("87000");
  await page
    .getByRole("navigation", { name: "Разделы месяца" })
    .getByRole("link", { name: /Расходы и план/ })
    .click();
  await expect(page.getByRole("alertdialog")).toContainText("Несохранённые изменения");
  await page.getByRole("button", { name: "Остаться", exact: true }).click();
  await expect(page.getByLabel("Фактическая зарплата после налогов", { exact: true })).toHaveValue(
    /87/,
  );
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let sent = () => {};
  const held = new Promise<void>((resolve) => {
    sent = resolve;
  });
  await page.route("**/api/incomes/**", async (route) => {
    if (route.request().method() === "GET") return route.continue();
    const response = await route.fetch();
    sent();
    await gate;
    await route.fulfill({ response });
  });
  await page.getByRole("button", { name: "Сохранить", exact: true }).click();
  await held;
  await page
    .getByRole("navigation", { name: "Разделы месяца" })
    .getByRole("link", { name: /Расходы и план/ })
    .click();
  await expect(page.getByRole("alertdialog")).toContainText("Сохранение ещё не подтверждено");
  await page.getByRole("button", { name: "Вернуться к форме" }).click();
  await page.goBack();
  await expect(page.getByRole("alertdialog")).toContainText("Сохранение ещё не подтверждено");
  await page.getByRole("button", { name: "Вернуться к форме" }).click();
  await expect(
    page.getByLabel("Фактическая зарплата после налогов", { exact: true }),
  ).toBeVisible();
  release();
  await expect(page.getByRole("status").filter({ hasText: /^Сохранено$/ })).toBeVisible();
  await page.unroute("**/api/incomes/**");
  await tile(page, /Расходы и план/);
  await page.getByLabel("Категория расхода", { exact: true }).fill("Synthetic жильё");
  await page.getByLabel("Сумма расхода", { exact: true }).fill("10000");
  await page.getByRole("button", { name: "Добавить расход", exact: true }).click();
  await expect(
    page
      .getByRole("region", { name: "Расходы месяца" })
      .getByRole("cell", { name: "Synthetic жильё", exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("Категория расхода", { exact: true })).toHaveValue("");
  await expect(page.getByRole("status").filter({ hasText: /^Сохранено$/ })).toBeVisible();
  await tile(page, /Депозиты, накопления и деньги/);
  await page.getByRole("button", { name: "+ Добавить вклад", exact: true }).click();
  await page
    .getByLabel("Название вклада", { exact: true })
    .fill("Синтетический длинный вклад: все суммы и действия доступны");
  await page.getByLabel("Баланс вклада", { exact: true }).fill("12345678.90");
  await page.getByLabel("Годовая ставка %", { exact: true }).fill("12");
  await page.getByRole("button", { name: "Добавить вклад", exact: true }).click();
  await expect(page.getByRole("cell", { name: /^Синтетический длинный вклад/ })).toBeVisible();
  await expect(page.getByLabel("Название вклада", { exact: true })).toHaveValue("");
  await expect(
    page.getByRole("status").filter({
      hasText:
        /^Вклад «Синтетический длинный вклад: все суммы и действия доступны» сохранён; данные перечитаны\.$/,
    }),
  ).toBeVisible();
  await expect
    .poll(() => page.evaluate(() => window.history.state?.monthNavigationGuard), {
      timeout: 30_000,
    })
    .toBeUndefined();
  await fits(page);
  await page.reload();
  await expect(page.locator('[aria-current="page"]').filter({ hasText: /Депозиты/ })).toBeVisible();
  await expect(page.getByRole("cell", { name: /^Синтетический длинный вклад/ })).toBeVisible();
  await page.getByRole("link", { name: "← К месяцу", exact: true }).first().click();
  await expect(page.locator("#month-work-area")).toHaveCount(0);
  await page.goBack();
  await expect(page.getByRole("button", { name: "+ Добавить вклад", exact: true })).toBeVisible();

  await tile(page, /Брокерские выписки/);
  const buffers = await Promise.all(
    ["a", "b"].map(async (suffix) =>
      (await request.get(`/api/synthetic-broker-source/issue1317-october-${suffix}`)).body(),
    ),
  );
  const uploaded = await uploadMonthFiles(page, [
    {
      name: "Брокерский 7313171 (01.10.40-31.10.40).xml",
      mimeType: "application/xml",
      buffer: buffers[0],
    },
    { name: "broken.xml", mimeType: "application/xml", buffer: Buffer.from("<broken>") },
    {
      name: "Брокерский 7313172 (01.10.40-31.10.40).xml",
      mimeType: "application/xml",
      buffer: buffers[1],
    },
  ]);
  expect(uploaded.results[1]).toMatchObject({
    index: 1,
    item: null,
    error: { code: expect.any(String) },
  });
  expect(uploaded.results.filter((row: { error: unknown }) => row.error === null)).toHaveLength(2);
  for (const [index, alias] of [
    [0, "7313171"],
    [2, "7313172"],
  ] as const) {
    expect(uploaded.results[index].item.source_accounts).toEqual([`${alias}-000`]);
    expect(uploaded.results[index].item.intake_id).toEqual(expect.any(Number));
  }
  const savedFiles = page.getByRole("region", { name: "Файлы месяца" });
  await expect(savedFiles.getByText("broken.xml", { exact: true })).toHaveCount(0);
  for (const filename of [
    "Брокерский 7313171 (01.10.40-31.10.40).xml",
    "Брокерский 7313172 (01.10.40-31.10.40).xml",
  ])
    await expect(savedFiles.getByText(filename, { exact: true })).toHaveCount(1);
  await openDisclosure(page, "Ручной разбор и технические детали");
  // Upload ACK also retires the pending-write history sentinel. Wait for its
  // asynchronous POP before starting a new account navigation (as after Save).
  await expect
    .poll(() => page.evaluate(() => window.history.state?.monthNavigationGuard), {
      timeout: 30_000,
    })
    .toBeUndefined();
  const automaticReceipts = await (
    await request.get(`/api/broker-months?reporting_month_id=${id}`)
  ).json();
  expect(automaticReceipts).toHaveLength(2);
  expect(
    new Set(automaticReceipts.map((batch: { account_id: number }) => batch.account_id)).size,
  ).toBe(2);
  for (const batch of automaticReceipts) {
    expect(batch.status).toBe("draft");
    expect(batch.bookkeeping_ready).toBe(true);
    expect(batch.accepted.position_ids).toHaveLength(2);
    const readback = await (await request.get(`/api/broker-months/${batch.request_id}`)).json();
    expect(readback.accepted.source_digest).toBe(batch.accepted.source_digest);
    expect(readback.accepted.projection_digest).toBe(batch.accepted.projection_digest);
  }
  const savedSources = await (await request.get(`/api/months/${id}/broker-sources`)).json();
  expect(
    savedSources.items.filter((item: { kind: string }) => item.kind === "mybroker_xml"),
  ).toHaveLength(2);
  await page.screenshot({ path: info.outputPath("october-sources.png"), fullPage: true });
  const batches = await (await request.get(`/api/broker-months?reporting_month_id=${id}`)).json();
  expect(batches).toHaveLength(2);
  expect(new Set(batches.map((batch: { account_id: number }) => batch.account_id)).size).toBe(2);
  for (const batch of batches) expect(batch.accepted.position_ids).toHaveLength(2);
  await tile(page, /Закрыть месяц/);
  await expect(page.locator('dl[aria-label="Итоги месяца"]')).toBeVisible();
  await expect(page.getByRole("list", { name: "Заполнение месяца" })).toHaveCount(0);
  await page.getByText("Подробнее о проверках", { exact: true }).click();
  await page.getByTestId("final-review-card-income_budget").getByRole("link").first().click();
  await expect(page).toHaveURL(/panel=income/);
  await expect(page.getByLabel("Фактическая зарплата после налогов", { exact: true })).toHaveValue(
    /87/,
  );
  await tile(page, /Закрыть месяц/);
  await expect(page.locator('dl[aria-label="Итоги месяца"]')).toBeVisible();
  const close = page.getByRole("button", { name: "Закрыть месяц", exact: true });
  await expect(close).toBeEnabled();
  await page.screenshot({ path: info.outputPath("october-final.png"), fullPage: true });
  let closePosts = 0;
  await page.route(`**/api/months/${id}/close`, async (route) => {
    closePosts++;
    await route.fetch();
    await route.abort("failed");
  });
  await close.click();
  await page.getByRole("button", { name: "Закрыть", exact: true }).click();
  await expect(page.getByText("Месяц закрыт", { exact: true }).first()).toBeVisible();
  expect(closePosts).toBe(1);
  await page.reload();
  await expect(page.getByText("Месяц закрыт", { exact: true }).first()).toBeVisible();
  await tile(page, /Зарплата и другие доходы/);
  await expect(page.getByLabel("Фактическая зарплата после налогов", { exact: true })).toHaveCount(
    0,
  );
  const incomeReadout = page.locator("#month-work-area");
  await expect(incomeReadout.getByText("На руки", { exact: true })).toBeVisible();
  await expect(incomeReadout).toContainText(/87\s*000\s*₽/);
  await page.screenshot({ path: info.outputPath("october-closed.png"), fullPage: true });
});

for (const width of [1280, 1440, 1920])
  for (const zoom of [1, 1.25, 1.5]) {
    test(`Month desktop ${width} at ${zoom * 100}% CSS zoom: deposit data and actions fit`, async ({
      page,
      request,
    }, info) => {
      const month = await (
        await request.post("/api/months", {
          data: {
            year: 2042 + [1280, 1440, 1920].indexOf(width),
            month: Math.round(zoom * 4),
            snapshot_date: `${2042 + [1280, 1440, 1920].indexOf(width)}-${String(Math.round(zoom * 4)).padStart(2, "0")}-28`,
            source: "manual",
          },
        })
      ).json();
      const deposit = await request.post("/api/deposits", {
        data: {
          reporting_month_id: month.id,
          account_id: 2,
          name: "Синтетический длинный вклад: название переносится и остаётся читаемым",
          deposit_type: "deposit",
          balance: { amount: "12345678.90", currency: "RUB" },
          annual_rate: "12.50",
          actual_interest_received: { amount: "12345.67", currency: "RUB" },
        },
      });
      expect(deposit.ok()).toBe(true);
      await page.setViewportSize({ width, height: 1000 });
      await page.goto("/v2/data/months");
      await page.evaluate((value) => {
        document.documentElement.style.zoom = String(value);
      }, zoom);
      await expect(page.getByRole("link", { name: "Открыть", exact: true }).first()).toBeVisible();
      const aligned = await page
        .getByRole("link", { name: "Открыть", exact: true })
        .evaluateAll((links) => links.map((link) => link.getBoundingClientRect().x));
      expect(Math.max(...aligned) - Math.min(...aligned)).toBeLessThan(1);
      await fits(page);
      await page.screenshot({ path: info.outputPath("months.png"), fullPage: true });
      await page.goto(`/v2/close?month=${month.id}`);
      await page.evaluate((value) => {
        document.documentElement.style.zoom = String(value);
      }, zoom);
      await expect(page.getByRole("navigation", { name: "Разделы месяца" })).toBeVisible();
      await fits(page);
      await page.screenshot({ path: info.outputPath("tiles.png"), fullPage: true });
      await tile(page, /Депозиты, накопления и деньги/);
      const table = page.locator(".month-deposits-table");
      await expect(table.getByLabel(/^Баланс —/)).toHaveValue("12 345 678,9");
      await expect(table.getByLabel(/^Получено —/)).toHaveValue("12 345,67");
      await expect(table.getByRole("button", { name: /Действия для вклада/ })).toBeVisible();
      await fits(page);
      await page.screenshot({ path: info.outputPath("deposits.png"), fullPage: true });
      await table.getByRole("button", { name: /Действия для вклада/ }).click();
      await page.getByRole("menuitem", { name: /Изменить/ }).click();
      const fields = await table
        .locator(
          'td[data-label="Баланс"] input, td[data-label="Получено"] input, input[aria-label^="Ставка —"], select[aria-label^="Тип —"]',
        )
        .evaluateAll((inputs) =>
          inputs.map((element) => {
            const input = element as HTMLInputElement | HTMLSelectElement;
            const style = getComputedStyle(input);
            const context = document.createElement("canvas").getContext("2d");
            if (!context) throw new Error("Canvas unavailable");
            context.font = style.font;
            const text =
              input instanceof HTMLSelectElement
                ? (input.selectedOptions[0]?.textContent ?? "")
                : input.value;
            return {
              text,
              required: context.measureText(text).width,
              available:
                input.clientWidth -
                Number.parseFloat(style.paddingLeft) -
                Number.parseFloat(style.paddingRight) -
                (input instanceof HTMLSelectElement ? 24 : 0),
            };
          }),
        );
      expect(fields).toHaveLength(4);
      for (const field of fields)
        expect(field.required, field.text).toBeLessThanOrEqual(field.available);
      await fits(page);
      await page.screenshot({ path: info.outputPath("deposit-edit.png"), fullPage: true });
      await page.getByRole("button", { name: "Отмена", exact: true }).click();
      await expect(table.getByRole("textbox")).toHaveCount(2);
      await expect(table.getByRole("combobox")).toHaveCount(0);
      await expect(table.getByLabel(/^Баланс —/)).toHaveValue("12 345 678,9");
      await expect(table.getByLabel(/^Получено —/)).toHaveValue("12 345,67");
      await tile(page, /Брокерские выписки/);
      const sourceDetails = page
        .getByTestId("broker-sources-technical-details")
        .locator(":scope > summary");
      await expect(sourceDetails).toBeVisible();
      await expect(sourceDetails.locator("..")).not.toHaveAttribute("open");
      await expect(page.getByRole("button", { name: /Загрузить файлы/ })).toBeVisible();
      await fits(page);
      await sourceDetails.focus();
      await page.keyboard.press("Enter");
      await expect(sourceDetails.locator("..")).toHaveAttribute("open", "");
      await expect(page.getByRole("region", { name: "Состояние источников месяца" })).toContainText(
        /Полных месячных оригиналов:/,
      );
      await expect(page.getByLabel("Счёт источника месяца", { exact: true })).toBeVisible();
      await fits(page);
      await page.screenshot({ path: info.outputPath("sources.png"), fullPage: true });
      await tile(page, /Закрыть месяц/);
      await expect(page.locator('dl[aria-label="Итоги месяца"]')).toBeVisible();
      await fits(page);
      await page.screenshot({ path: info.outputPath("final.png"), fullPage: true });
    });
  }

test("manual Money review refreshes saved decisions and account totals without reload", async ({
  page,
  request,
}) => {
  test.setTimeout(90_000);
  const month = await request.post("/api/months", {
    data: { year: 2045, month: 3, snapshot_date: "2045-03-31", source: "manual" },
  });
  expect(month.status()).toBe(201);
  const { id } = await month.json();
  const alias = "9513381";
  const account = await request.post("/api/accounts", {
    data: { name: "Synthetic manual review", account_type: "brokerage", external_code: alias },
  });
  expect(account.status()).toBe(201);
  const xml = await (await request.get("/api/synthetic-broker-source/money")).text();
  const file = {
    name: `Брокерский ${alias} (01.03.45-31.03.45).xml`,
    mimeType: "application/xml",
    buffer: Buffer.from(
      xml.replaceAll("1234567", alias).replaceAll("2030", "2045").replaceAll(".03.30", ".03.45"),
    ),
  };
  let applies = 0;
  page.on("request", (req) => {
    if (
      req.method() === "POST" &&
      (req.url().endsWith("/api/broker-months/apply") ||
        (req.url().includes("/broker-sources/xml/") && req.url().endsWith("/auto-process")))
    )
      applies++;
  });
  await page.goto(`/v2/close?month=${id}&panel=brokers`);
  await uploadMonthFiles(page, [file]);
  const sources = page.getByTestId("month-month-sources");
  const decisions = sources.getByRole("button", { name: "Не принимать", exact: true });
  await expect(decisions).toHaveCount(3, { timeout: 30_000 });
  const funding = (await openBrokerResult(page)).getByRole("row", {
    name: /Пополнения и переводы/,
  });
  await expect(funding).toContainText("Нужна проверка");
  expect(applies).toBe(1);
  await openDisclosure(page, "Ручной разбор и технические детали");
  await openDisclosure(page, "Подробнее о данных и закрытии");
  await page.getByText("Принять денежные операции в этот черновик").click();
  await page.getByLabel(/Оригинальные XML с денежными операциями/).setInputFiles(file);
  const preview = page.getByRole("button", { name: "Проверить денежные операции", exact: true });
  await preview.click();
  const rows = page.getByRole("table", { name: "Все наблюдения по денежным операциям" });
  await rows
    .getByRole("row")
    .filter({ hasText: "account_cash_in_candidate" })
    .getByRole("checkbox")
    .check();
  await preview.click();
  await page
    .getByRole("checkbox", { name: /Я подтверждаю перечисленные решения по денежным операциям/ })
    .check();
  await page
    .getByRole("button", { name: "Принять выбранные денежные операции", exact: true })
    .click();
  await expect(
    page.getByRole("table", { name: "Сохранённые денежные операции и доказательства покупки" }),
  ).toContainText("50 000", { timeout: 30_000 });
  await expect(decisions).toHaveCount(2);
  await openBrokerResult(page);
  await expect(funding).toContainText("Нет к подтверждению");
  expect(applies).toBe(2);
});

test("income totals keep distinct payments after retry, edit, reload and Back", async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 1366, height: 900 });
  const created = await request.post("/api/months", {
    data: { year: 2042, month: 7, snapshot_date: "2042-07-31", source: "manual" },
  });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  const money = (amount: string) => ({ amount, currency: "RUB" });
  for (const [type, amount] of [
    ["bonus", "120.90"],
    ["bonus", "380.15"],
    ["cashback", "12.15"],
    ["cashback", "21.46"],
  ]) {
    const saved = await request.post("/api/incomes", {
      data: {
        reporting_month_id: id,
        income_type: type,
        name: type === "bonus" ? "Разовая премия" : "По карте",
        gross_amount: money(amount),
        net_amount: money(amount),
        tax_amount: money("0.00"),
        received_at: "2042-07-18",
        include_in_cash_flow: true,
        include_in_passive_income: false,
        is_recurring: false,
      },
    });
    expect(saved.ok()).toBeTruthy();
  }
  const url = `/api/incomes?month_id=${id}`;
  const before = await (await request.get(url)).json();
  await page.route("**/api/incomes?month_id=*", (route) => route.abort(), { times: 1 });
  await page.goto(`/v2/close?month=${id}&panel=income`);
  const section = page.getByRole("region", { name: "Зарплата и прочее" });
  await section.getByRole("button", { name: "Повторить загрузку" }).click();
  const bonus = section.locator("summary").filter({ hasText: "Премии на руки" });
  await expect(bonus).toContainText(/501,05\s*₽/);
  await expect(section.locator("summary").filter({ hasText: "Кэшбэк (2)" }).last()).toContainText(
    /33,61\s*₽/,
  );
  await bonus.focus();
  await page.keyboard.press("Enter");
  await expect(section.getByText("Разовая премия", { exact: false }).first()).toBeVisible();
  await fits(page);
  await section.getByLabel("Дополнительный доход").fill("100");
  await section.getByRole("button", { name: "Сохранить", exact: true }).click();
  await expect(section.getByRole("button", { name: /Сохранить|Сохраняем/ })).toHaveCount(0);
  await expect.poll(async () => (await (await request.get(url)).json()).length).toBe(5);
  await page.reload();
  await expect(bonus).toContainText(/501,05\s*₽/);
  await tile(page, /Расходы и план/);
  await page.goBack();
  await expect(bonus).toBeVisible();
  expect(await (await request.get(url)).json()).toEqual(expect.arrayContaining(before));
});
