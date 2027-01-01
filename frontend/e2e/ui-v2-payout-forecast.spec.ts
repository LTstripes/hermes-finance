import { expect, type Locator, type Page, test } from "@playwright/test";
import type { DraftPayoutContext, DraftPayoutResult } from "../src/api/payouts";
import { toKopecks } from "../src/lib/money";
import { payrollFixture } from "../src/test/monthSalaryTaxFixtures";
import { totalIncomeFixture } from "../src/test/totalIncomeFixture";

import {
  makeUiV2PassiveHistory,
  makeUiV2Workflow,
  uiV2Accounts,
  uiV2Instruments,
  uiV2Months,
} from "../src/test/uiV2Fixtures";

const payoutMonth = uiV2Months.find((row) => row.id === 12);
const closedPayoutMonth = uiV2Months.find((row) => row.id === 91);
if (!payoutMonth || !closedPayoutMonth) throw new Error("Synthetic payout month is missing");
const refreshLabel = "Обновить прогноз Т-Инвест";
const currentCheckDate = "2031-08-31T12:00:00Z";
const payoutPosition = {
  id: 701,
  reporting_month_id: 12,
  account_id: 3,
  instrument_id: 11,
  quantity: "10",
};

async function assertSingleLine(cells: Locator) {
  expect(await cells.count()).toBeGreaterThan(0);
  const broken = await cells.evaluateAll((elements) =>
    elements.flatMap((element) => {
      const range = document.createRange();
      range.selectNodeContents(element);
      const lines = [...range.getClientRects()].filter((rect) => rect.width);
      const box = (element.closest("td") ?? element).getBoundingClientRect();
      return new Set(lines.map((line) => line.top)).size === 1 &&
        lines.every(
          (line) =>
            line.left >= box.left - 1 &&
            line.right <= box.right + 1 &&
            line.right <= window.innerWidth,
        )
        ? []
        : [element.textContent];
    }),
  );
  expect(broken).toEqual([]);
}

test("ui-v2 Payouts fit desktop widths, zoom and 720px tables @viewport-owned", async ({
  page,
}, testInfo) => {
  await installPayoutApi(page);
  await page.goto("/v2/data/payouts?month=12");
  const main = page.getByRole("region", { name: "Основной прогноз" });
  await expect(main.getByRole("table", { name: /^Выплаты/ })).toBeVisible();
  for (const width of [1024, 1280, 1440, 1920]) {
    for (const zoom of width === 1024 ? [1] : [1, 1.25]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate((value) => {
        document.documentElement.style.zoom = String(value);
      }, zoom);
      await assertNoPageOverflow(page);
      const dates = main.locator("table tbody td:first-child");
      await assertSingleLine(dates);
      const table = main.getByRole("table", { name: /^Выплаты/ });
      expect(
        await table.evaluate((element) => element.scrollWidth <= element.clientWidth + 1),
      ).toBe(true);
      await main.evaluate((element) => {
        element.style.maxWidth = "720px";
      });
      await assertSingleLine(dates);
      expect(
        await table.evaluate((element) => element.scrollWidth <= element.clientWidth + 1),
      ).toBe(true);
      await page.screenshot({
        path: testInfo.outputPath(`payouts-${width}-${zoom}.png`),
        fullPage: true,
      });
      await main.evaluate((element) => {
        element.style.maxWidth = "";
      });
    }
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  await showLargePayout(page);
  await expect(main.locator("dd").first()).toHaveText("≈ 4 567 890 ₽");
  await expect(main.locator("dd").first()).toHaveAttribute("title", /4\s567\s890,12\s₽/);
  await main.evaluate((element) => {
    document.documentElement.style.zoom = "1.25";
    element.style.maxWidth = "720px";
  });
  await assertSingleLine(main.locator("dd").first());
  await assertSingleLine(main.locator("td:last-child > span").first());
  await assertNoPageOverflow(page);
});

function money(amount: string) {
  return { amount, currency: "RUB" };
}

const payoutCalendar = [
  {
    year: 2031,
    month: 9,
    coupon: money("100.00"),
    dividend: money("200.00"),
    interest: money("0.00"),
    redemption: money("1000.00"),
    other: money("0.00"),
    passive_net: money("300.00"),
    total_net: money("1300.00"),
    items: [
      {
        source_kind: "manual",
        source_id: 1,
        expected_date: "2031-09-10",
        flow_type: "dividend",
        account_id: 3,
        account_name: "Синтетический брокерский счёт",
        instrument_id: 10,
        instrument_name: "Синтетическая акция",
        expected_net_amount: money("200.00"),
        is_confirmed: false,
        is_approximate: false,
        manual_source: "manual",
        provider: null,
        provider_instrument_uid: null,
        provider_identity_key: null,
        provider_lifecycle: null,
        reconciliation_id: null,
        counting_decision: null,
        linked_manual_id: null,
        linked_provider_payout_id: null,
      },
      {
        source_kind: "manual",
        source_id: 2,
        expected_date: "2031-09-10",
        flow_type: "redemption",
        account_id: 3,
        account_name: "Синтетический брокерский счёт",
        instrument_id: 11,
        instrument_name: "Синтетическая облигация",
        expected_net_amount: money("1000.00"),
        is_confirmed: false,
        is_approximate: false,
        manual_source: "manual",
        provider: null,
        provider_instrument_uid: null,
        provider_identity_key: null,
        provider_lifecycle: null,
        reconciliation_id: null,
        counting_decision: null,
        linked_manual_id: null,
        linked_provider_payout_id: null,
      },
      {
        source_kind: "provider",
        source_id: 501,
        expected_date: "2031-09-10",
        flow_type: "coupon",
        account_id: 3,
        account_name: "Синтетический брокерский счёт",
        instrument_id: 11,
        instrument_name: "Синтетическая облигация",
        expected_net_amount: money("100.00"),
        is_confirmed: null,
        is_approximate: false,
        manual_source: null,
        provider: "t_invest",
        provider_instrument_uid: "SYNTHETIC-UID-001",
        provider_identity_key: "SYNTHETIC-K-1",
        provider_lifecycle: "active",
        reconciliation_id: null,
        counting_decision: null,
        linked_manual_id: null,
        linked_provider_payout_id: null,
      },
    ],
  },
];

const updatedCalendar = payoutCalendar.map((month) => ({
  ...month,
  coupon: money("125.00"),
  passive_net: money("325.00"),
  total_net: money("1325.00"),
  items: month.items.map((item) =>
    item.source_kind === "provider" ? { ...item, expected_net_amount: money("125.00") } : item,
  ),
}));

function assertCalendarTotals(calendar: typeof payoutCalendar) {
  for (const bucket of calendar) {
    let passive = 0n;
    for (const kind of ["coupon", "dividend", "interest", "other", "redemption"] as const) {
      const sum = bucket.items
        .filter((item) => item.flow_type === kind)
        .reduce((total, item) => total + toKopecks(item.expected_net_amount.amount), 0n);
      expect(toKopecks(bucket[kind].amount)).toBe(sum);
      if (kind !== "redemption") passive += sum;
    }
    expect(toKopecks(bucket.passive_net.amount)).toBe(passive);
    expect(toKopecks(bucket.total_net.amount)).toBe(passive + toKopecks(bucket.redemption.amount));
  }
}

const payoutPreview = {
  reporting_month_id: 12,
  account_id: 3,
  instrument_id: 11,
  position_snapshot_id: 701,
  quantity: "10",
  provider: "t_invest",
  instrument_uid: "SYNTHETIC-UID-001",
  rows: [
    {
      status: "new",
      reporting_month_id: 12,
      account_id: 3,
      instrument_id: 11,
      position_snapshot_id: 701,
      quantity: "10",
      provider: "t_invest",
      instrument_uid: "SYNTHETIC-UID-001",
      event_kind: "coupon",
      identity_key: "SYNTHETIC-K-1",
      payment_date: "2031-09-10",
      per_unit_amount: "10.00",
      currency: "RUB",
      total_amount: money("100.00"),
      provider_status: "ok",
      source_method: "GetBondCoupons",
      applied_payout_id: null,
      applied_lifecycle: null,
      manual_candidate_ids: [],
      reconciliation: null,
      selectable: true,
      default_selected: true,
      fingerprint: "synthetic-fp-1",
      message: null,
    },
  ],
};

async function installPayoutApi(
  page: Page,
  mode: "normal" | "partial" | "offline" = "normal",
  scope: "draft" | "current" = "draft",
) {
  const month = scope === "current" ? closedPayoutMonth : payoutMonth;
  if (!month) throw new Error("Synthetic payout month is missing");
  const forecastPath = `/api/months/${month.id}/${scope === "current" ? "current" : "draft"}-payouts`;
  const position = {
    ...payoutPosition,
    id: scope === "current" ? 702 : payoutPosition.id,
    reporting_month_id: month.id,
  };
  const contextItem: DraftPayoutContext["items"][number] = {
    account_id: position.account_id,
    account_name: "Синтетический брокерский счёт",
    instrument_id: position.instrument_id,
    instrument_name: "Синтетическая облигация",
    isin: "RU000SYNTH01",
    position_snapshot_id: position.id,
    quantity: position.quantity,
    eligible: true,
    reason_codes: [],
  };
  const secondPosition = { ...position, id: 703, account_id: 2 };
  const secondItem = {
    ...contextItem,
    position_snapshot_id: secondPosition.id,
    account_id: secondPosition.account_id,
    account_name: "Синтетический ИИС",
  };
  const contextItems = mode === "partial" ? [contextItem, secondItem] : [contextItem];
  const historicalCalendarUrl = `/api/payouts/calendar?month_id=${month.id}&forecast_version=v1`;
  const calendarUrl = `${historicalCalendarUrl}${scope === "current" ? "&current=true" : ""}`;
  let offline = false;
  let refreshed = false;
  const calls: string[] = [];
  const posts: string[] = [];
  const refreshBodies: unknown[] = [];
  const errors: string[] = [];
  const unhandled: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route(
    (url) => url.pathname.startsWith("/api/"),
    async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      const pathname = url.pathname;
      calls.push(`${request.method()} ${pathname}${url.search}`);
      if (request.method() === "POST") posts.push(`POST ${pathname}`);
      if (request.method() === "GET" && pathname === "/api/months") {
        await route.fulfill({ json: uiV2Months });
        return;
      }
      if (request.method() === "GET" && pathname === "/api/months/working-status") {
        await route.fulfill({ json: { month: payoutMonth, completed_steps: 6, total_steps: 10 } });
        return;
      }
      if (request.method() === "GET" && pathname === `/api/months/${month.id}`) {
        await route.fulfill({ json: month });
        return;
      }
      if (request.method() === "GET" && pathname === "/api/accounts") {
        await route.fulfill({ json: uiV2Accounts });
        return;
      }
      if (request.method() === "GET" && pathname === "/api/instruments") {
        await route.fulfill({ json: uiV2Instruments });
        return;
      }
      if (request.method() === "GET" && pathname === "/api/positions") {
        await route.fulfill({
          json:
            url.searchParams.get("month_id") === String(month.id)
              ? mode === "partial"
                ? [position, secondPosition]
                : [position]
              : [],
        });
        return;
      }
      if (request.method() === "GET" && pathname === "/api/instruments/11/market-mapping") {
        await route.fulfill({
          json: {
            instrument_id: 11,
            state: mode === "partial" ? "unmapped" : "mapped",
            identity:
              mode === "partial"
                ? null
                : {
                    provider: "t_invest",
                    provider_instrument_id: "SYNTHETIC-UID-001",
                    provider_venue_id: null,
                  },
            instrument_isin: "RU000SYNTH01",
            legacy_moex_secid: null,
          },
        });
        return;
      }
      if (request.method() === "GET" && pathname === forecastPath && !url.search) {
        if (offline) {
          await route.abort();
          return;
        }
        const body: DraftPayoutContext = {
          reporting_month_id: month.id,
          snapshot_date: month.snapshot_date,
          status: scope === "current" ? "closed" : "draft",
          context_digest: (refreshed ? "c" : "a").repeat(64),
          view_digest: (refreshed ? "d" : "b").repeat(64),
          eligible_positions: contextItems.length,
          items: contextItems,
          ...(scope === "current" && { forecast_as_of: refreshed ? currentCheckDate : null }),
        };
        await route.fulfill({ json: body });
        return;
      }
      if (request.method() === "POST" && pathname === `${forecastPath}/refresh` && !url.search) {
        refreshBodies.push(request.postDataJSON());
        if (offline) {
          await route.abort();
          return;
        }
        refreshed = true;
        const body: DraftPayoutResult = {
          reporting_month_id: month.id,
          readback_digest: "d".repeat(64),
          summary: {
            updated: 1,
            unchanged: 0,
            unsupported: 0,
            needs_review: 0,
            error: mode === "partial" ? 1 : 0,
          },
          items: [
            { ...contextItem, status: "updated", saved_payout_ids: scope === "draft" ? [501] : [] },
            ...(mode === "partial"
              ? [
                  {
                    ...secondItem,
                    status: "error",
                    reason_codes: ["provider_error"],
                    saved_payout_ids: [],
                  },
                ]
              : []),
          ],
        };
        await route.fulfill({ json: body });
        return;
      }
      const deferred = url.searchParams.get("include_comparisons") === "false";
      if (deferred) url.searchParams.delete("include_comparisons");
      if (
        request.method() === "GET" &&
        [calendarUrl, historicalCalendarUrl, `${calendarUrl}&from_date=2031-08-01`].includes(
          pathname + url.search,
        )
      ) {
        if (offline) {
          await route.abort();
          return;
        }
        const data =
          refreshed &&
          (pathname + url.search === calendarUrl || url.searchParams.get("current") === "true")
            ? updatedCalendar
            : payoutCalendar;
        await route.fulfill({
          json: deferred
            ? data.map((bucket) => ({
                ...bucket,
                items: bucket.items.map((item) => ({
                  ...item,
                  comparison_key:
                    item.flow_type === "redemption"
                      ? undefined
                      : `${item.flow_type}-${item.expected_net_amount.amount}`,
                })),
              }))
            : data,
        });
        return;
      }
      if (
        request.method() === "GET" &&
        pathname + url.search ===
          "/api/payouts/calendar/comparison?month_id=12&forecast_version=v1&comparison_key=coupon-100.00"
      ) {
        await route.fulfill({
          json: {
            comparison_key: "coupon-100.00",
            comparison: {
              quantity: "10",
              quantity_date: month.snapshot_date,
              market_date: month.snapshot_date,
              purchase_percent: "2.50",
              market_percent: "2.00",
            },
          },
        });
        return;
      }
      if (
        request.method() === "GET" &&
        pathname === `/api/months/${month.id}/payout-refresh-status`
      ) {
        if (offline) {
          await route.abort();
          return;
        }
        await route.fulfill({
          json: {
            reporting_month_id: month.id,
            positions_changed: mode === "partial" ? 1 : 0,
            items: [],
            forecast_as_of: refreshed ? currentCheckDate : "2031-08-30T12:00:00Z",
            automatic_refresh: {
              status: mode === "partial" ? "partial" : mode === "offline" ? "error" : "completed",
              message: "",
              reason_codes:
                mode === "partial"
                  ? ["mapping_ambiguous", "possible_manual_duplicate"]
                  : mode === "offline"
                    ? ["provider_unavailable"]
                    : [],
            },
          },
        });
        return;
      }
      if (request.method() === "GET" && pathname === `/api/months/${month.id}/cash-flow-ladder`) {
        await route.fulfill({
          json: {
            as_of_date: month.snapshot_date,
            forecast_version: "v1",
            months: [],
            upcoming_30_days: {
              from_date: month.snapshot_date,
              to_date: "2031-09-30",
              items: [],
              passive_income: money("300.00"),
              redemption_principal: money("1000.00"),
              deposit_interest_estimate: money("123.00"),
              forecast_passive_income: money("423.00"),
            },
          },
        });
        return;
      }
      if (request.method() === "GET" && pathname === "/api/analytics/risk-allocation") {
        const metric = {
          support: { status: "supported", reason_codes: [] },
          top_n: 5,
          denominator: money("300.00"),
          top_amount: money("300.00"),
          top_share_pct: "100.00",
          items: [],
          excluded: [],
        };
        await route.fulfill({
          json: {
            reporting_month_id: month.id,
            as_of_date: month.snapshot_date,
            payout_concentration: metric,
            redemption_concentration: metric,
          },
        });
        return;
      }
      if (request.method() === "GET" && pathname === "/api/expected-flows") {
        await route.fulfill({ json: [] });
        return;
      }
      if (request.method() === "GET" && pathname === `/api/months/${month.id}/close-readiness`) {
        await route.fulfill({
          json: {
            ...month,
            can_close: false,
            items: [],
          },
        });
        return;
      }
      if (request.method() === "GET" && pathname === "/api/months/12/close-workflow") {
        await route.fulfill({ json: makeUiV2Workflow({ monthId: 12 }) });
        return;
      }
      if (
        request.method() === "GET" &&
        pathname === "/api/broker-months" &&
        url.search === "?reporting_month_id=12"
      ) {
        await route.fulfill({ json: [] });
        return;
      }
      if (request.method() === "POST" && pathname === "/api/months/12/payout-preview") {
        await route.fulfill({ json: payoutPreview });
        return;
      }
      if (request.method() === "POST" && pathname === "/api/months/12/payout-batch-preview") {
        await route.fulfill({
          json: {
            reporting_month_id: 12,
            forecast_version: "v1",
            summary: {
              total_positions: 1,
              eligible_positions: 1,
              with_events: 1,
              without_events: 0,
              errors: 0,
              skipped: 0,
            },
            items: [
              {
                account_id: 3,
                instrument_id: 11,
                position_snapshot_id: 701,
                provider: "t_invest",
                instrument_uid: "SYNTHETIC-UID-001",
                status: "previewed",
                message: null,
                preview: payoutPreview,
              },
            ],
          },
        });
        return;
      }
      if (request.method() === "POST" && pathname === "/api/months/12/payout-apply") {
        await route.fulfill({
          json: {
            success: true,
            selected_count: 1,
            items: [
              {
                payout_id: 501,
                revision_id: 1,
                revision_kind: "APPLY",
                provider: "t_invest",
                instrument_uid: "SYNTHETIC-UID-001",
                event_kind: "coupon",
                identity_key: "SYNTHETIC-K-1",
                lifecycle: "active",
                total_amount: money("100.00"),
                reconciliation_id: null,
                counting_decision: null,
                expected_cash_flow_id: null,
              },
            ],
            error_code: null,
            message: null,
          },
        });
        return;
      }
      unhandled.push(`${request.method()} ${pathname}${url.search}`);
      await route.fulfill({
        status: 404,
        json: {
          error: { code: "fixture_missing", message: "Synthetic route missing", details: [] },
        },
      });
    },
  );
  return {
    errors,
    calls,
    posts,
    refreshBodies,
    unhandled,
    goOffline: () => {
      offline = true;
    },
  };
}

async function expectForecastActions(main: Locator) {
  await expect(
    main
      .getByRole("button")
      .filter({ hasText: /Перечитать календарь|Подробности|Обновить прогноз Т-Инвест/ }),
  ).toHaveText(["Перечитать календарь", "Подробности", refreshLabel]);
  return main.getByRole("button", { name: refreshLabel, exact: true });
}

async function assertNoPageOverflow(page: Page) {
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
  ).toBe(true);
}

for (const viewport of [{ name: "desktop", width: 1366, height: 900 }]) {
  test(`native payout forecast ${viewport.name}: preview/apply, keyboard, contained scroll`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    const api = await installPayoutApi(page);
    await page.goto("/v2/data/payouts?month=12");
    await expect(page.getByRole("heading", { level: 1, name: "Доходы" })).toBeVisible();
    const main = page.getByRole("region", { name: "Основной прогноз" });
    await expect(main.getByRole("heading", { name: "Прогноз на 12 месяцев" })).toBeVisible();
    expect(api.posts).toEqual([]);
    await expect(await expectForecastActions(main)).toBeEnabled();
    await expect(main.locator("dd").first()).toHaveText("≈ 300 ₽");
    await expect(main.locator("dd").nth(2)).toHaveText("1 000 ₽");
    await expect(main).not.toContainText(/t_invest|SYNTHETIC-UID|completed|active/);
    await expect(main.getByRole("table", { name: /Выплаты Сентябрь\s2031/ })).toBeVisible();
    await expect(main.getByText("возврат капитала, не доход")).toBeVisible();
    await expect(page.getByRole("button", { name: "Проверить выплаты T-Invest" })).toHaveCount(0);
    await assertNoPageOverflow(page);
    const tableOverflow = await main
      .getByRole("table", { name: /Выплаты Сентябрь\s2031/ })
      .evaluate((element) => element.scrollWidth > element.clientWidth + 1);
    expect(tableOverflow).toBe(false);
    await expect(main.getByText("Приблизительно", { exact: false })).toHaveCount(1);
    await page.screenshot({
      path: testInfo.outputPath(`${viewport.name}-payout-calendar.png`),
      fullPage: true,
    });

    const table = main.getByRole("table", { name: /^Выплаты/ });
    await expect(table.locator("td:nth-child(3)")).toHaveText(["Дивиденд", "Купон"]);
    await expect(table.locator("td:last-child > span")).toHaveText(["200 ₽", "100 ₽"]);
    expect(api.calls.some((call) => call.includes("/calendar/comparison?"))).toBe(false);
    await table.getByText("Доли купона").press("Enter");
    await expect(table.getByText(/К стоимости покупки/)).toContainText("2,50%");
    expect(api.calls.some((call) => call.includes("comparison_key=dividend"))).toBe(false);
    await table.getByText("Доли купона").press("Enter");

    // Keyboard opens the single-click disclosure before an explicit preview.
    await main.getByRole("button", { name: "Подробности" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("button", { name: "Проверить в Т-Инвестициях" })).toBeVisible();
    await expect(
      page.getByRole("link", { name: "Загрузка файлов месяца · PDF выплат" }),
    ).toHaveAttribute("href", "/v2/close?month=12&panel=brokers");
    // Explicit preview behind a button.
    await page.getByRole("button", { name: "Проверить выплаты T-Invest" }).click();
    await expect(page.getByText("Новая").first()).toBeVisible();
    expect(api.posts).toEqual(["POST /api/months/12/payout-preview"]);

    // Keyboard: focus apply, confirm with Enter, cancel with Escape (no write).
    const applyButton = page.getByRole("button", { name: /Применить выбранные \(1\)/ });
    await applyButton.focus();
    await expect(applyButton).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alertdialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    expect(api.posts.filter((call) => call === "POST /api/months/12/payout-apply")).toHaveLength(0);

    // Keyboard confirm: Enter opens, Tab reaches confirm, Enter applies.
    await applyButton.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toBeVisible();
    const confirmButton = dialog.getByRole("button", { name: /Применить \(1\)/ });
    await confirmButton.focus();
    await expect(confirmButton).toBeFocused();
    await page.screenshot({
      path: testInfo.outputPath(`${viewport.name}-payout-confirm.png`),
      fullPage: true,
    });
    await page.keyboard.press("Enter");
    await expect(page.getByText(/Применено выплат: 1/)).toBeVisible();
    expect(api.posts.filter((call) => call === "POST /api/months/12/payout-apply")).toHaveLength(1);
    await assertNoPageOverflow(page);
    await expect(api.errors).toEqual([]);
  });

  test(`native payout forecast ${viewport.name}: legacy return opens the single Month Close panel`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    const api = await installPayoutApi(page);
    await page.goto(
      "/v2/data/payouts?month=12&from=monthly-close-v2&step=future_payouts&monthId=12",
    );
    await expect(page.getByRole("heading", { level: 1, name: "Доходы" })).toBeVisible();
    const backToClose = page.getByRole("link", { name: "Вернуться к закрытию" });
    await expect(backToClose).toHaveAttribute("href", "/v2/close?month=12&step=future_payouts");
    await backToClose.focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/v2\/close\?month=12&step=future_payouts$/);
    await expect(page.locator('dl[aria-label="Итоги месяца"]')).toBeVisible();
    await expect(page.getByRole("list", { name: "Шаги закрытия" })).toHaveCount(0);
    await expect(page.getByRole("heading", { level: 1, name: "Август 2031" })).toBeVisible();
    await assertNoPageOverflow(page);
    await expect(api.errors).toEqual([]);
  });
}

test("ui-v2 payout forecast: saved calendar without eligible positions @viewport-owned", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1024, height: 682 });
  const api = await installPayoutApi(page);
  await page.route("**/api/months/12/draft-payouts", (route) =>
    route.fulfill({
      json: {
        reporting_month_id: 12,
        snapshot_date: payoutMonth.snapshot_date,
        status: "draft",
        context_digest: "a".repeat(64),
        view_digest: "b".repeat(64),
        eligible_positions: 0,
        items: [],
      },
    }),
  );
  await page.goto("/v2/data/payouts?month=12");
  const main = page.getByRole("region", { name: "Основной прогноз" });
  const read = main.getByRole("button", { name: "Перечитать календарь" });
  const refresh = await expectForecastActions(main);
  await expect(refresh).toBeDisabled();
  await expect(refresh).toHaveAccessibleDescription("Запросит обновление у Т-Инвест.");
  await expect(read).toHaveAccessibleDescription(/сохранённый прогноз без запроса к Т-Инвест/);
  await expect(main.locator("dd").first()).toHaveText("≈ 300 ₽");
  await main.screenshot({ path: testInfo.outputPath("saved-forecast.png") });
  const before = api.calls.length;
  await read.press("Enter");
  await expect
    .poll(() =>
      api.calls.slice(before).some((call) => call.startsWith("GET /api/payouts/calendar?")),
    )
    .toBe(true);
  await expect(read).toBeEnabled();
  expect(api.posts).toEqual([]);
  await assertNoPageOverflow(page);
});

test("returning through Income after refresh keeps the new 14/30-day totals on one client", async ({
  page,
}) => {
  await page.clock.setFixedTime(new Date("2031-08-01T12:00:00Z"));
  const api = await installPayoutApi(page, "normal", "current");
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const amount = money(api.posts.length ? "300.00" : "100.00");
    const item = {
      ...payoutCalendar[0].items[2],
      expected_date: "2031-08-10",
      expected_net_amount: amount,
      component: "coupon",
    };
    const bucket = {
      ...payoutCalendar[0],
      month: 8,
      items: [item],
      coupon: amount,
      dividend: money("0.00"),
      redemption: money("0.00"),
      passive_net: amount,
      total_net: amount,
    };
    const window = {
      from_date: "2031-08-01",
      items: [item],
      passive_income: amount,
      redemption_principal: money("0.00"),
      deposit_estimates: [],
    };
    const ladder = {
      as_of_date: "2031-07-31",
      forecast_version: "v1",
      months: [],
      warnings: [],
      upcoming_14_days: { ...window, days: 14, to_date: "2031-08-15" },
      upcoming_30_days: { ...window, days: 30, to_date: "2031-08-31" },
    };
    switch (url.pathname) {
      case "/api/payouts/calendar":
        return route.fulfill({ json: [bucket] });
      case "/api/months/91/cash-flow-ladder":
        return route.fulfill({ json: ladder });
      case "/api/months/91/income-plan-overview":
        return route.fulfill({ json: { summary: null, ladder } });
      case "/api/incomes/payroll/91":
        return route.fulfill({ json: payrollFixture(91) });
      case "/api/analytics/total-income":
        return route.fulfill({ json: totalIncomeFixture() });
      case "/api/analytics/passive-income":
        return route.fulfill({ json: makeUiV2PassiveHistory() });
      case "/api/planned-budget/comparison":
      case "/api/savings":
        return route.fulfill({ json: [] });
      default:
        return route.fallback();
    }
  });
  const main = page.getByRole("region", { name: "Основной прогноз" });
  const overview = page
    .getByRole("navigation", { name: "Разделы дохода и планов" })
    .getByRole("link", { name: "Обзор" });
  const all = page.getByRole("link", { name: "Все выплаты →" });
  await page.goto("/v2/income?payoutRange=14");
  await expect(page.getByTestId("income-upcoming-passive")).toHaveText("≈ 100 ₽");
  await all.click();
  await expect(main.locator("dd").first()).toHaveText("≈ 100 ₽");
  await main.getByRole("button", { name: refreshLabel }).click();
  await expect(main.locator("dd").first()).toHaveText("≈ 300 ₽");
  await overview.click();
  await expect(page.getByTestId("income-upcoming-passive")).toHaveText("≈ 300 ₽");
  await all.click();
  for (const days of [14, 30]) {
    await main.getByRole("button", { name: `${days} дней` }).click();
    await expect(main.getByRole("table", { name: `Выплаты за ${days} дней` })).toContainText(
      "300 ₽",
    );
    await expect(main.locator("dd").first()).toHaveText("≈ 300 ₽");
  }
  expect(api.posts).toEqual(["POST /api/months/91/current-payouts/refresh"]);
  expect(api.errors).toEqual([]);
  expect(api.unhandled).toEqual([]);
});

for (const scope of ["draft", "current"] as const) {
  test(`ui-v2 payout forecast: explicit keyboard refresh for ${scope} confirms calendar readback`, async ({
    page,
  }) => {
    assertCalendarTotals(payoutCalendar);
    assertCalendarTotals(updatedCalendar);
    await page.clock.setFixedTime(new Date("2031-08-01T12:00:00Z"));
    const api = await installPayoutApi(page, "normal", scope);
    const isCurrent = scope === "current";
    const monthId = isCurrent ? 91 : 12;
    const pagePath = "/v2/data/payouts";
    const contextPath = `/api/months/${monthId}/${scope}-payouts`;
    const historicalCalendarPath = `/api/payouts/calendar?month_id=${monthId}&forecast_version=v1`;
    const calendarPath = `${historicalCalendarPath}${isCurrent ? "&current=true" : ""}`;
    await page.goto(isCurrent ? pagePath : `${pagePath}?month=12`);
    const main = page.getByRole("region", { name: "Основной прогноз" });
    const refresh = await expectForecastActions(main);
    await expect(refresh).toBeEnabled();
    await expect(main.locator("dd").first()).toHaveText("≈ 300 ₽");
    if (isCurrent) {
      await expect(page.locator("#payout-forecast-month")).toHaveValue("91");
      await expect(main.getByRole("heading", { name: "Текущий прогноз" })).toBeVisible();
      await expect(main.getByText(/Количество на 31\.07\.2031/)).toBeVisible();
    }
    expect(api.posts).toEqual([]);
    await main.getByRole("button", { name: "Перечитать календарь" }).click();
    await expect(main.getByRole("button", { name: "Перечитать календарь" })).toBeEnabled();
    expect(api.posts).toEqual([]);

    const beforeRefresh = api.calls.length;
    await refresh.focus();
    await expect(refresh).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(main.getByText("Обновлено позиций: 1; без изменений: 0.")).toBeVisible();
    await expect(main.locator("dd").first()).toHaveText("≈ 325 ₽");
    await expect(
      main.getByRole("table", { name: /^Выплаты/ }).locator("td:last-child > span"),
    ).toHaveText(["200 ₽", "125 ₽"]);
    expect(api.posts).toEqual([`POST ${contextPath}/refresh`]);
    expect(api.refreshBodies).toEqual([{ context_digest: "a".repeat(64), forecast_version: "v1" }]);
    const refreshCall = api.calls.indexOf(`POST ${contextPath}/refresh`, beforeRefresh);
    expect(refreshCall).toBeGreaterThanOrEqual(beforeRefresh);
    expect(api.calls.slice(refreshCall + 1)).toEqual(
      expect.arrayContaining([`GET ${contextPath}`, `GET ${calendarPath}`]),
    );

    if (isCurrent) {
      await expect(main.getByText(/Дата обновления прогноза: 31\.08\.2031/)).toBeVisible();
      const beforeHistory = api.calls.length;
      await page.getByRole("link", { name: "Прогноз на момент закрытия" }).click();
      await expect(main.locator("dd").first()).toHaveText("≈ 300 ₽");
      expect(api.calls.slice(beforeHistory)).toContain(
        `GET ${historicalCalendarPath}&include_comparisons=false`,
      );
      await expect(main.getByRole("button", { name: refreshLabel })).toHaveCount(0);
      await page.getByRole("link", { name: "Текущий прогноз" }).click();
      await expect(main.locator("dd").first()).toHaveText("≈ 325 ₽");
    }
    await page.reload();
    await expect(main.locator("dd").first()).toHaveText("≈ 325 ₽");
    expect(api.posts).toEqual([`POST ${contextPath}/refresh`]);
    expect(api.unhandled).toEqual([]);
    expect(api.errors).toEqual([]);
  });
}

for (const mode of ["partial", "offline"] as const) {
  test(`simplified payout forecast desktop: ${mode} retains dated saved payments`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width: 1366, height: 900 });
    const api = await installPayoutApi(page, mode);
    await page.goto("/v2/data/payouts?month=12");
    const main = page.getByRole("region", { name: "Основной прогноз" });
    const attention = main.getByRole("status", { name: "Требует внимания" });
    await expect(main.getByRole("table", { name: /^Выплаты/ })).toBeVisible();
    const refresh = await expectForecastActions(main);
    await expect(refresh).toBeEnabled();
    expect(api.posts).toEqual([]);
    await expect(main).toContainText("Последний прогноз: 30.08.2031");
    await expect(attention).toContainText(
      mode === "partial" ? "Прогноз неполный" : "Обновление недоступно",
    );
    if (mode === "partial") {
      await expect(attention).toContainText("нет сопоставления с T-Invest");
      await expect(attention).toContainText("Есть конфликт выплат");
      await refresh.click();
      await expect(main.getByText("Обновлено позиций: 1; без изменений: 0.")).toBeVisible();
      await expect(main.getByText(/Не удалось обновить часть данных/)).toBeVisible();
      await expect(main.locator("dd").first()).toHaveText("≈ 325 ₽");
    } else {
      await expect(attention).toContainText("Показан прежний прогноз");
      api.goOffline();
      await refresh.click();
      await expect(main.getByText(/Не удалось подтвердить результат/)).toBeVisible();
      await expect(
        main.getByRole("button", { name: "Проверить сохранённые прогнозы" }),
      ).toBeVisible();
      await expect(refresh).toBeDisabled();
      await main.getByRole("button", { name: "Перечитать календарь" }).click();
      await expect(
        main.getByRole("button", { name: "Перечитать календарь", exact: true }),
      ).toBeEnabled();
      await expect(main.getByRole("table", { name: /^Выплаты/ })).toBeVisible();
      await expect(attention).toContainText("Последний прогноз: 30.08.2031");
      await expect(main.locator("dd").first()).toHaveText("≈ 300 ₽");
    }
    await expect(main).not.toContainText(
      /mapping_ambiguous|possible_manual_duplicate|provider_unavailable/,
    );
    expect(api.posts).toEqual(["POST /api/months/12/draft-payouts/refresh"]);
    expect(api.unhandled).toEqual([]);
    expect(api.errors).toEqual([]);
    await assertNoPageOverflow(page);
    await page.screenshot({ path: testInfo.outputPath(`payout-${mode}.png`), fullPage: true });
  });
}

test("legacy statement import stays collapsed and expands on hash navigation and reload", async ({
  page,
}) => {
  const api = await installPayoutApi(page);
  await page.goto("/v2/data/payouts?month=12");
  const disclosure = page.locator("details#statement-import");
  const input = page.getByLabel("PDF отчёта Alfa");
  await expect(disclosure).toBeVisible();
  await expect(disclosure).not.toHaveAttribute("open");
  await expect(input).toBeHidden();

  const summary = disclosure.locator("summary");
  await summary.focus();
  await page.keyboard.press("Enter");
  await expect(disclosure).toHaveAttribute("open");
  await expect(input).toBeVisible();
  await summary.click();
  await expect(input).toBeHidden();

  await page.evaluate(() => {
    window.location.hash = "statement-import";
  });
  await expect(disclosure).toHaveAttribute("open");
  await expect(input).toBeVisible();
  await expect(page.getByRole("region", { name: "Основной прогноз" })).toBeVisible();

  await page.reload();
  await expect(disclosure).toHaveAttribute("open");
  await expect(input).toBeVisible();
  expect(api.posts).toEqual([]);
  expect(api.errors).toEqual([]);
});

async function showLargePayout(page: Page) {
  const large = money("4567890.12");
  await page.route("**/api/payouts/calendar?**", (route) =>
    route.fulfill({
      json: [
        {
          ...payoutCalendar[0],
          coupon: large,
          dividend: money("0.00"),
          redemption: money("0.00"),
          passive_net: large,
          total_net: large,
          items: [{ ...payoutCalendar[0].items[2], expected_net_amount: large }],
        },
      ],
    }),
  );
  await page.reload();
}

test("annual payout calendar keeps the last partial month and never invents a thirteenth estimate", async ({
  page,
}) => {
  await installPayoutApi(page);
  const zero = money("0.00");
  const dated = {
    ...payoutCalendar[0],
    coupon: zero,
    dividend: zero,
    redemption: zero,
    interest: money("500.00"),
    passive_net: money("500.00"),
    total_net: money("500.00"),
    items: [
      {
        ...payoutCalendar[0].items[0],
        flow_type: "interest",
        expected_net_amount: money("500.00"),
      },
    ],
  };
  const edge = {
    ...payoutCalendar[0],
    year: 2032,
    month: 8,
    dividend: zero,
    redemption: zero,
    passive_net: money("100.00"),
    total_net: money("100.00"),
    items: [{ ...payoutCalendar[0].items[2], expected_date: "2032-08-15", source_id: 992 }],
  };
  await page.route("**/api/payouts/calendar?**", (route) => route.fulfill({ json: [dated, edge] }));
  let deposit: string | null = null;
  await page.route("**/api/months/12/cash-flow-ladder**", (route) =>
    route.fulfill({
      json: {
        as_of_date: "2031-08-30",
        forecast_version: "v1",
        months: Array.from({ length: 12 }, (_, i) => ({
          year: i < 5 ? 2031 : 2032,
          month: ((7 + i) % 12) + 1,
          deposit_interest: money(deposit ?? "0.00"),
          passive_income: money(deposit ?? "0.00"),
          items: i === 1 ? dated.items : [],
        })),
        upcoming_30_days: {
          from_date: "2031-08-30",
          to_date: "2031-09-29",
          items: dated.items,
          passive_income: money("500.00"),
          redemption_principal: zero,
          deposit_interest_estimate: zero,
          forecast_passive_income: money("500.00"),
          deposit_estimates:
            deposit == null
              ? []
              : [
                  {
                    deposit_id: 1,
                    name: "Банк",
                    account_name: "Вклад",
                    amount: money(deposit),
                    included_in_forecast: false,
                  },
                ],
        },
      },
    }),
  );
  await page.goto("/v2/data/payouts?month=12");
  const forecast = page.getByRole("region", { name: "Основной прогноз" });
  const sums = forecast.locator("dl").first().locator("dd");
  const periods = forecast.getByLabel("Месяц выплат");
  await expect(periods.locator("option")).toHaveCount(13);
  await expect(sums).toHaveText(["≈ 600 ₽", "—", "0 ₽"]);
  await expect(forecast).toContainText("Нет снимков вкладов");
  const chart = forecast.getByRole("group", { name: "Прогноз выплат по месяцам" });
  await chart.getByRole("button", { name: /Сентябрь/ }).hover();
  await expect(chart.getByRole("tooltip")).toContainText("500 ₽ по датам");
  await forecast.getByRole("button", { name: "30 дней" }).click();
  await expect(sums).toHaveText(["≈ 500 ₽", "—", "0 ₽"]);
  await expect(forecast).toContainText("Нет снимков вкладов");
  deposit = "0.00";
  await page.reload();
  await expect(sums).toHaveText(["≈ 500 ₽", "≈ 0 ₽", "0 ₽"]);
  await expect(forecast).not.toContainText("Нет снимков вкладов");
  deposit = "700.00";
  await page.reload();
  await forecast.getByRole("button", { name: "12 месяцев" }).click();
  await expect(sums).toHaveText(["≈ 600 ₽", "≈ 8 400 ₽", "0 ₽"]);
  await expect(forecast).toContainText(
    "Проценты с датой заменяют оценку по тому же счёту за соответствующий месяц.",
  );
  await expect(forecast).toContainText(
    "За пределами оценки по вкладам показаны только выплаты с датой.",
  );
  await chart.getByRole("button", { name: /Август.*2032/ }).click();
  await expect(periods).toHaveValue("2032-08");
  await expect(chart.getByRole("tooltip")).not.toContainText("Вклады без даты");
  await expect(forecast.getByRole("table", { name: /Выплаты Август/ })).toContainText("15.08.2032");
});
