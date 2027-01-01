import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import {
  april,
  basketFixture,
  contextFixture,
  detailFixture,
  longHistoryContext,
  longHistoryOverview,
  longHistoryPeriods,
  may,
  overviewFixture,
} from "./returns/fixtures";
import type { Period } from "./returns/model";
import { monthReturnsPath } from "./returns/monthLink";
import { ReturnsLegacyRedirect } from "./returns/ReturnsLegacyRedirect";
import UiV2ReturnsAccountPage from "./UiV2ReturnsAccountPage";

test("portfolio month navigation uses calendar boundaries across years and leap days", () => {
  expect(monthReturnsPath({ year: 2031, month: 1 })).toContain("start=2030-12-31&end=2031-01-31");
  expect(monthReturnsPath({ year: 2032, month: 2 })).toContain("start=2032-01-31&end=2032-02-29");
});

test("a legacy portfolio flag never hides the selected exact capital rate", async () => {
  install((url) =>
    url.pathname.endsWith("overview")
      ? Promise.resolve(
          response({
            ...overviewFixture("portfolio", may),
            portfolio_return_unavailable_reason: "portfolio_monthly_return_not_supported",
          }),
        )
      : undefined,
  );
  setup(`/v2/returns/account?scope=portfolio&start=${may.start}&end=${may.end}`);
  const capital = await screen.findByRole("region", { name: /Ликвидный капитал/ });
  expect(capital).toHaveTextContent("Точная TWRR+1,7%");
  expect(screen.queryByText(/Данные разных счетов/)).toBeNull();
  expect(screen.queryByRole("region", { name: "Нет данных о доходности" })).toBeNull();
});

function portfolio(period = may, exact: string | null = null) {
  const original = overviewFixture("portfolio", period);
  return {
    ...original,
    instruments: [],
    history: [],
    all_history: null,
    selected: {
      ...original.selected,
      pnl: { ...original.selected.pnl, method: "PERF04A", value: null, reason_codes: [] },
      rate: {
        ...original.selected.rate,
        method: "twrr",
        unit: "percentage_points",
        value: exact,
        reason_codes:
          exact === null
            ? [
                "not_computable_scope_membership_history_missing",
                "not_computable_external_flows_incomplete",
              ]
            : [],
      },
      dividends: { ...original.selected.dividends, value: null },
      coupons: { ...original.selected.coupons, value: null },
    },
    portfolio_scope: {
      reporting_month_id: period.end === may.end ? 54 : 49,
      accounts: ["Брокерский", "ИИС", "Вклад", "Резерв"].map((name, index) => ({
        id: index + 1,
        name,
        for_statements: index < 2,
        account_type: ["brokerage", "iis", "deposit", "other"][index],
        membership:
          index === 3 ? "excluded" : index === 0 && exact === null ? "unknown" : "included",
        opening_assets: index === 2 ? ["deposit"] : [],
        closing_assets: index === 2 ? ["deposit", "gold"] : [],
      })),
    },
  };
}

function calendarMonth(period: Period, estimate = {}, exact: string | null = null) {
  const row = {
    ...period,
    kind: "month",
    estimate: {
      method: "daily_twrr",
      status: "estimated",
      value: "-0.015",
      reason: null,
      account_ids: [2, 1],
      account_count: 2,
      pnl_kopecks: "-12500",
      xirr_period: "0.003",
      modified_dietz: "-0.012",
      xirr_annualized: "0.77",
      warnings: ["statement_adjustment", "assumed_flow"],
      ...estimate,
    },
    exact_twrr: exact == null ? null : { basis: "statement_no_external_flows", value: exact },
  };
  return { end: period.end, groups: [{ label: "Вместе", account_ids: [1, 2], rows: [row] }] };
}

const portfolioUrl = `/v2/returns/account?scope=portfolio&start=${may.start}&end=${may.end}`;
const statementPanel = () => screen.findByRole("region", { name: "Брокерские счета по выпискам" });

test("statement numbers, warnings and links stay separate from historical scope and missing flows", async () => {
  install((url) => {
    if (url.pathname.endsWith("overview")) return Promise.resolve(response(portfolio()));
    if (url.pathname.endsWith("statement-periods"))
      return Promise.resolve(response(calendarMonth(may)));
  });
  setup(portfolioUrl);
  const panel = await statementPanel();
  await within(panel).findByText("Дневная TWRR · оценка");
  expect(panel).toHaveTextContent("−125 ₽");
  expect(panel).toHaveTextContent("−1,5%");
  expect(panel).toHaveTextContent("XIRR за период+0,3%");
  expect(panel).toHaveTextContent("Дитц за период−1,2%");
  expect(panel).not.toHaveTextContent("77,0%");
  expect(panel).toHaveTextContent(/комиссий исключена/);
  expect(panel).toHaveTextContent(/по назначению платежа/);
  expect(within(panel).getByRole("link")).toHaveAttribute(
    "href",
    "/v2/returns?view=results&month=54&statement_year=1&statement_detail=month",
  );
  const capital = screen.getByRole("region", { name: /Ликвидный капитал/ });
  expect(capital).toHaveTextContent("Нужно подтвердить участие · Брокерский");
  expect(capital).toHaveTextContent(/нужна и дата закрытия предыдущего месяца/);
  expect(capital).toHaveTextContent("Исключены · Резерв");
  expect(capital).toHaveTextContent(/внешних пополнений/);
  expect(capital).not.toHaveTextContent("−125 ₽");
  fireEvent.click(within(capital).getByText(/Вклады, накопительные/));
  expect(capital).toHaveTextContent("Золото · Вклад (только конец)");
  const diagnostics = `/v2/returns/account?start=${may.start}&end=${may.end}&scope=portfolio&diagnostics=performance`;
  expect(within(capital).getByRole("link", { name: "Проверить состав счетов" })).toHaveAttribute(
    "href",
    `${diagnostics}&prepare_reason=membership_history&prepare_account=1#performance-preparation`,
  );
  expect(within(capital).getByRole("link", { name: "Сверить вводы и выводы" })).toHaveAttribute(
    "href",
    `${diagnostics}#funding-review`,
  );
});

test("exact statement zero wins over daily rate and capital percentage points stay independent", async () => {
  install((url) => {
    if (url.pathname.endsWith("overview")) return Promise.resolve(response(portfolio(may, "2.5")));
    if (url.pathname.endsWith("statement-periods"))
      return Promise.resolve(response(calendarMonth(may, { pnl_kopecks: "0" }, "0")));
  });
  setup(portfolioUrl);
  const panel = await statementPanel();
  await within(panel).findByText("Точная TWRR");
  expect(panel).toHaveTextContent(/Точная TWRR0(,0)?%/);
  expect(panel).not.toHaveTextContent("−1,5%");
  expect(screen.getByRole("region", { name: /Ликвидный капитал/ })).toHaveTextContent("+2,5%");
});

test.each(["account", "dates", "group", "count"])(
  "rejects a mismatched statement %s",
  async (mismatch) => {
    const calendar = calendarMonth(may);
    const group = calendar.groups[0];
    if (mismatch === "account") group.account_ids = [1];
    if (mismatch === "dates") group.rows[0].start = april.start;
    if (mismatch === "group") group.label = "Брокерский";
    if (mismatch === "count") group.rows[0].estimate.account_count = 1;
    install((url) => {
      if (url.pathname.endsWith("overview"))
        return Promise.resolve(response(portfolio(may, "2.5")));
      if (url.pathname.endsWith("statement-periods")) return Promise.resolve(response(calendar));
    });
    setup(portfolioUrl);
    const panel = await statementPanel();
    await within(panel).findByText(/Общего расчёта за эти даты нет/);
    expect(panel).not.toHaveTextContent("−125 ₽");
    expect(screen.getByRole("region", { name: /Ликвидный капитал/ })).toHaveTextContent("+2,5%");
  },
);

test("only a verified one-account selection can use its own calendar row", async () => {
  const data = portfolio();
  data.portfolio_scope.accounts[1].for_statements = false;
  const calendar = calendarMonth(may, { account_ids: [1], account_count: 1 });
  calendar.groups[0].account_ids = [1];
  calendar.groups[0].label = "Единственный брокерский";
  install((url) => {
    if (url.pathname.endsWith("overview")) return Promise.resolve(response(data));
    if (url.pathname.endsWith("statement-periods")) return Promise.resolve(response(calendar));
  });
  setup(portfolioUrl);
  const panel = await statementPanel();
  await within(panel).findByText("Дневная TWRR · оценка");
  expect(panel).toHaveTextContent("Брокерский счёт по выпискам");
  expect(panel).not.toHaveTextContent("ИИС");
  expect(panel).toHaveTextContent("−125 ₽");
});

test("changing month retires a late reply and preserves P&L without intermediate quotes", async () => {
  let complete: (r: Response) => void = () => {};
  const calls = install((url) => {
    const period = url.searchParams.get("end") === may.end ? may : april;
    if (url.pathname.endsWith("overview") && url.searchParams.get("scope") === "portfolio")
      return Promise.resolve(
        response(portfolio({ ...period, start: url.searchParams.get("start") ?? period.start })),
      );
    if (!url.pathname.endsWith("statement-periods")) return;
    return period === may
      ? new Promise((resolve) => {
          complete = resolve;
        })
      : Promise.resolve(
          response(
            calendarMonth(april, {
              status: "unavailable",
              value: null,
              pnl_kopecks: "123400",
              reason: "missing_price",
            }),
          ),
        );
  });
  setup(portfolioUrl);
  await statementPanel();
  fireEvent.change(screen.getByRole("combobox", { name: "Отчётный месяц" }), {
    target: { value: `${april.start}/${april.end}` },
  });
  await screen.findByText(/проверь котировки/);
  await act(async () => complete(response(calendarMonth(may))));
  const panel = await statementPanel();
  expect(panel).toHaveTextContent("+1 234 ₽");
  expect(panel).toHaveTextContent("XIRR за период+0,3%");
  expect(panel).not.toHaveTextContent("−125 ₽");
  choosePeriod(april.start, may.end);
  await screen.findByRole("region", { name: /Ликвидный капитал/ });
  expect(screen.queryByRole("region", { name: "Брокерские счета по выпискам" })).toBeNull();
  expect(calls.filter((path) => path.includes("statement-periods"))).toHaveLength(2);
});

test("month is retained between statement account and portfolio and a failed calendar can retry", async () => {
  let attempt = 0;
  install((url) => {
    if (url.pathname.endsWith("overview") && url.searchParams.get("scope") === "portfolio")
      return Promise.resolve(response(portfolio(april, "0")));
    if (url.pathname.endsWith("statement-periods"))
      return Promise.resolve(++attempt === 1 ? response({}, 503) : response(calendarMonth(april)));
  });
  setup(`/v2/returns/account?scope=source:SYNTH-A&start=${april.start}&end=${april.end}`);
  fireEvent.click(await screen.findByRole("button", { name: "Общий портфель" }));
  const panel = await statementPanel();
  fireEvent.click(await within(panel).findByRole("button", { name: "Повторить" }));
  await within(panel).findByText("Дневная TWRR · оценка");
  expect(screen.getByTestId("location")).toHaveTextContent(`start=${april.start}&end=${april.end}`);
  fireEvent.click(screen.getByRole("button", { name: "Учебный счёт Б" }));
  await waitFor(() =>
    expect(screen.queryByRole("region", { name: "Брокерские счета по выпискам" })).toBeNull(),
  );
  expect(screen.getByTestId("location")).toHaveTextContent("scope=source%3ASYNTH-B");
});

function choosePeriod(start: string, end: string) {
  fireEvent.click(screen.getByText("Свой интервал", { exact: true }));
  fireEvent.change(screen.getByLabelText("Начальная стоимость на"), { target: { value: start } });
  fireEvent.change(screen.getByLabelText("Конечная стоимость на"), { target: { value: end } });
  fireEvent.click(screen.getByRole("button", { name: /^Показать$/ }));
}
function Location() {
  const location = useLocation();
  return (
    <output data-testid="location">
      {location.search}
      {location.hash}
    </output>
  );
}
const response = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
function install(override?: (url: URL) => Promise<Response> | undefined) {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((input: string) => {
      const url = new URL(input, "http://localhost");
      calls.push(url.pathname + url.search);
      const custom = override?.(url);
      if (custom) return custom;
      // Host/navigation tests do not invent DTOs for independent diagnostics.
      if (!url.pathname.startsWith("/api/returns/")) return Promise.resolve(response({}, 503));
      const scope = url.searchParams.get("scope") ?? "source:SYNTH-A";
      const period = {
        start: url.searchParams.get("start") ?? may.start,
        end: url.searchParams.get("end") ?? may.end,
      };
      return Promise.resolve(
        response(
          url.pathname.endsWith("basket")
            ? basketFixture(period, url.searchParams.get("categories") ?? undefined)
            : url.pathname.endsWith("context")
              ? contextFixture
              : url.pathname.endsWith("instrument")
                ? detailFixture(scope, period, url.searchParams.get("isin") ?? undefined)
                : overviewFixture(scope, period),
        ),
      );
    }),
  );
  return calls;
}
function setup(path = "/v2/returns/account?scope=source:SYNTH-A") {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[path]}>
        <Location />
        <Routes>
          <Route path="/v2/returns/account" element={<UiV2ReturnsAccountPage />} />
          <Route path="/v2/capital/monthly-returns" element={<ReturnsLegacyRedirect />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
afterEach(() => vi.unstubAllGlobals());

test("diagnostic history entry keeps its original source account and exact history interval", async () => {
  const calls = install();
  setup("/v2/returns/account?diagnostics=performance&period=history");
  await waitFor(() =>
    expect(screen.getByTestId("location")).toHaveTextContent("scope=source%3ASYNTH-A"),
  );
  expect(screen.getByTestId("location")).toHaveTextContent("start=2030-03-31&end=2030-05-31");
  expect(
    calls.some((call) => call.includes("/overview?") && call.includes("scope=portfolio")),
  ).toBe(false);
});

test("unscoped entry selects the first account with periods while an explicit portfolio stays explicit", async () => {
  install((url) =>
    url.pathname.endsWith("context")
      ? Promise.resolve(
          response({
            ...contextFixture,
            source_periods: { "source:SYNTH-B": contextFixture.source_periods["source:SYNTH-B"] },
          }),
        )
      : undefined,
  );
  setup("/v2/returns/account");
  await screen.findByRole("region", { name: "Результат периода" });
  expect(screen.getByTestId("location")).toHaveTextContent("scope=source%3ASYNTH-B");
  expect(screen.getByTestId("location")).toHaveTextContent(`start=${may.start}&end=${may.end}`);
  expect(screen.queryByRole("button", { name: "Учебный счёт А" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Общий портфель" }));
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("scope=portfolio"));
  await screen.findByRole("region", { name: "Результат периода" });
  expect(screen.getByRole("button", { name: "Общий портфель" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

test("partial months are labelled once and ordinary rows contain no disclosures or reason codes", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    data.selected.pnl.reason_codes = ["clean_partial_result"];
    data.history.forEach((row) => {
      row.pnl.reason_codes = ["clean_partial_result"];
    });
    return Promise.resolve(response(data));
  });
  setup();
  const result = await screen.findByRole("region", { name: "Результат периода" });
  expect(result).toHaveTextContent("Известная часть за период");
  const history = screen.getByRole("region", { name: "Известная часть по месяцам" });
  expect(within(history).getByRole("columnheader", { name: "Известная часть, ₽" })).toBeVisible();
  expect(within(history).getByRole("table").querySelector("details")).toBeNull();
  expect(within(history).getByRole("table")).not.toHaveTextContent(/ⓘ|clean_partial_result/);
  expect(screen.queryByRole("combobox", { name: "Период" })).toBeNull();
});

test("switching accounts replaces a foreign inception with its exact own history", async () => {
  const own = { start: "2031-05-11", end: "2031-09-30" };
  const calls = install((url) =>
    url.pathname.endsWith("context")
      ? Promise.resolve(
          response({
            ...contextFixture,
            source_periods: { ...contextFixture.source_periods, "source:SYNTH-B": [own] },
            source_history_periods: { "source:SYNTH-B": own },
          }),
        )
      : undefined,
  );
  setup(`/v2/returns/account?scope=source:SYNTH-A&start=${may.start}&end=${may.end}`);
  await screen.findByRole("region", { name: "Результат периода" });
  fireEvent.click(screen.getByRole("button", { name: /^Учебный счёт Б$/ }));
  await waitFor(() =>
    expect(screen.getByTestId("location")).toHaveTextContent("start=2031-05-11&end=2031-09-30"),
  );
  await screen.findByRole("region", { name: "Результат периода" });
  expect(
    calls.some(
      (call) => call.includes("scope=source%3ASYNTH-B") && call.includes("start=2030-04-30"),
    ),
  ).toBe(false);
});

test("unscoped CLOSED history opens the accepted portfolio even without saved statements", async () => {
  install((url) =>
    url.pathname.endsWith("context")
      ? Promise.resolve(
          response({
            ...contextFixture,
            accounts: contextFixture.accounts.filter((a) => a.basis === "accepted"),
          }),
        )
      : undefined,
  );
  setup("/v2/returns/account");
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("start=2030-04-30"));
  await screen.findByRole("region", { name: "Результат периода" });
  expect(screen.getByRole("button", { name: /^Общий портфель$/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  fireEvent.click(screen.getByText("Подробнее о данных", { exact: true }));
  expect(screen.getByRole("link", { name: "Открыть отчёты месяцев" })).toHaveAttribute(
    "href",
    "/v2/data/months",
  );
});

test("refresh reads context, overview and basket once in parallel and exposes context failure", async () => {
  let hold = false;
  let complete: (response: Response) => void = () => {};
  const calls = install((url) =>
    hold && url.pathname.endsWith("context")
      ? new Promise<Response>((resolve) => {
          complete = resolve;
        })
      : undefined,
  );
  setup("/v2/returns/account?scope=source:SYNTH-A&categories=gold&diagnostics=performance");
  await screen.findByRole("region", { name: "Результат периода" });
  hold = true;
  fireEvent.click(screen.getByRole("button", { name: "Обновить" }));
  await waitFor(() => {
    expect(calls.filter((c) => c.includes("/overview?"))).toHaveLength(2);
    expect(calls.filter((c) => c.includes("/basket?"))).toHaveLength(2);
  });
  expect(screen.queryByRole("region", { name: "Результат периода" })).toBeNull();
  await act(async () => complete(response(contextFixture)));
  await screen.findByRole("region", { name: "Результат периода" });
  expect(calls.filter((c) => c.includes("/overview?"))).toHaveLength(2);
  expect(calls.filter((c) => c.includes("/basket?"))).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Обновить" }));
  await act(async () => complete(response({}, 503)));
  await screen.findByText("Не удалось загрузить выбранную корзину.");
  expect(screen.queryByRole("region", { name: "Результат периода" })).toBeNull();
});

test("account opening keeps diagnostics outside the ordinary path", async () => {
  const calls = install();
  setup();
  await screen.findByRole("region", { name: "Результат периода" });
  expect(calls.filter((c) => c.includes("/basket?"))).toHaveLength(0);
  expect(screen.queryByRole("region", { name: "Моя доходность" })).toBeNull();
  expect(screen.queryByText("Дополнительная диагностика портфеля за выбранный период")).toBeNull();
  expect(screen.queryByText("Подробнее о данных")?.closest("details")).not.toHaveAttribute("open");
});

test("account authority is explicit in links and has no source/accepted selector", async () => {
  install();
  setup();
  await screen.findByRole("region", { name: "Результат периода" });
  const accounts = screen.getByRole("group", { name: "Счета" });
  expect(within(accounts).getByRole("button", { name: "Общий портфель" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  expect(screen.queryByRole("combobox", { name: "Представление" })).toBeNull();
});

test("proven alias URL normalizes only scope and preserves exact period/hash", async () => {
  const calls = install((url) =>
    url.pathname.endsWith("context")
      ? Promise.resolve(
          response({
            ...contextFixture,
            scope_aliases: { "source:OLD-A": "source:SYNTH-A" },
          }),
        )
      : undefined,
  );
  setup("/v2/returns/account?scope=source:OLD-A&start=2030-03-31&end=2030-04-30#details");
  await screen.findByRole("region", { name: "Результат периода" });
  expect(screen.getByTestId("location")).toHaveTextContent(
    "scope=source%3ASYNTH-A&start=2030-03-31&end=2030-04-30#details",
  );
  expect(calls.some((c) => c.includes("OLD-A") && !c.endsWith("context"))).toBe(false);
});

test("duplicate scope containing a proven alias stays invalid and never selects the first account", async () => {
  const calls = install((url) =>
    url.pathname.endsWith("context")
      ? Promise.resolve(
          response({
            ...contextFixture,
            scope_aliases: { "source:OLD-A": "source:SYNTH-A" },
          }),
        )
      : undefined,
  );
  const path =
    "/v2/returns/account?scope=source:OLD-A&scope=source:SYNTH-B&start=2030-03-31&end=2030-04-30";
  setup(path);
  await screen.findByRole("button", { name: /^Учебный счёт А$/ });
  expect(screen.getByTestId("location")).toHaveTextContent(path.slice(path.indexOf("?")));
  expect(screen.queryByRole("region", { name: "Результат периода" })).toBeNull();
  expect(calls.filter((c) => c.includes("/overview"))).toHaveLength(0);
});

test("partial history shows server RUB subtotal with coverage and no invented rate", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    data.available_months_total = {
      valuation_date: null,
      period: { start: "2030-03-31", end: "2030-06-30" },
      partial: true,
      pnl: { ...data.selected.pnl, value: "8000", method: "available_calendar_months" },
      included: [
        { start: "2030-03-31", end: "2030-04-30" },
        { start: "2030-05-31", end: "2030-06-30" },
      ],
      missing: [
        { period: { start: "2030-04-30", end: "2030-05-31" }, reason_codes: ["missing_endpoint"] },
      ],
      covered_months: 2,
      total_months: 3,
    };
    return Promise.resolve(response(data));
  });
  setup();
  await screen.findByRole("region", { name: "Результат периода" });
  fireEvent.click(screen.getByText("Подробнее о данных", { exact: true }));
  const card = screen.getByRole("region", { name: "За доступные месяцы" });
  expect(card).toHaveTextContent("За доступные месяцы · 2 из 3");
  expect(card).toHaveTextContent("+80 ₽");
  expect(card).not.toHaveTextContent("%");
  expect(screen.queryByRole("region", { name: "За всю историю" })).toBeNull();
  const info = within(card).getByLabelText("Подробнее: Покрытие доступных месяцев");
  fireEvent.click(info);
  expect(
    within(card).getByText(
      "Не хватает стоимости на границе периода. Месяц: 30.04.2030 — 31.05.2030.",
    ),
  ).toBeVisible();
  expect(within(card).getByText("Не учтён: 30.04.2030 — 31.05.2030")).toBeVisible();
});

test("missing name is explained in table, tops and lazy detail without a lookup", async () => {
  const calls = install((url) => {
    if (url.pathname.endsWith("overview")) {
      const data = overviewFixture();
      data.instruments[0].name = data.instruments[0].isin;
      return Promise.resolve(response(data));
    }
    if (url.pathname.endsWith("instrument")) {
      const data = detailFixture("source:SYNTH-A", may, "RU000A000001");
      data.name = data.isin;
      return Promise.resolve(response(data));
    }
  });
  setup();
  await screen.findByRole("region", { name: "Результат периода" });
  expect(screen.queryByLabelText("Подробнее: Название RU000A000001")).toBeNull();
  expect(screen.getByText("Название бумаги не найдено; показан ISIN.")).not.toBeVisible();
  fireEvent.click(
    within(screen.getByRole("table", { name: "Бумаги за период" })).getByRole("button", {
      name: /^RU000A000001$/,
    }),
  );
  await screen.findByText("Количество: 10 → 0");
  expect(screen.getAllByLabelText("Подробнее: Название RU000A000001")).toHaveLength(1);
  expect(calls.every((c) => c.startsWith("/api/returns/"))).toBe(true);
});

test("leaders show catalogue names and an honest single ISIN fallback", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    data.instruments[1].name = data.instruments[1].isin;
    return Promise.resolve(response(data));
  });
  setup();
  const tops = await screen.findByRole("region", { name: "Лидеры и отстающие" });
  const rows = within(tops).getAllByRole("listitem");
  expect(within(rows[0]).getByRole("button")).toHaveTextContent("Северные технологии");
  expect(rows[1]).toHaveTextContent("RU000A000002");
  expect(rows[1].querySelector("small")).toBeNull();
  expect(rows).toHaveLength(3);
});

test("account leaders rank full server results while partial amounts stay marked in the table", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    data.instruments[0].pnl.method = "clean_instrument_return_v1";
    data.instruments[0].pnl.reason_codes = ["clean_partial_result"];
    data.instruments[1].pnl.method = "clean_instrument_return_v1";
    data.instruments[1].pnl.reason_codes = [];
    return Promise.resolve(response(data));
  });
  setup();
  const tops = await screen.findByRole("region", { name: "Лидеры и отстающие" });
  expect(tops).not.toHaveTextContent("Северные технологии");
  expect(tops.querySelector("sup")).toBeNull();
  expect(tops).toHaveTextContent("Горизонт");
  const table = screen.getByRole("table", { name: "Бумаги за период" });
  expect(within(table).getByRole("row", { name: /Северные технологии/ })).toHaveTextContent(
    "неполный",
  );
  expect(table.querySelector("details")).toBeNull();
});

test("source seam context stays behind each metric's details while values remain visible", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    for (const [key, value] of Object.entries({
      pnl: "2700",
      rate: "0.027",
      coupons: "300",
      dividends: "200",
    })) {
      const metric = data.selected[key as "pnl" | "rate" | "coupons" | "dividends"];
      metric.value = value;
      metric.reason_codes = ["seam_mismatch"];
    }
    return Promise.resolve(response(data));
  });
  setup();
  const result = await screen.findByRole("region", { name: "Результат периода" });
  expect(result).toHaveTextContent("+27 ₽");
  expect(result).toHaveTextContent("+2,7%");
  const footer = screen.getByText("Подробнее о данных", { exact: true }).closest("details")!;
  const explanations = within(footer).getAllByText("Остатки соседних периодов расходятся.");
  for (const explanation of explanations) expect(explanation).not.toBeVisible();
  fireEvent.click(screen.getByText("Подробнее о данных", { exact: true }));
  for (const explanation of explanations) {
    const trigger = explanation.closest("details")?.querySelector("summary");
    if (!trigger) throw new Error("Missing metric explanation control");
    fireEvent.click(trigger);
    expect(explanation).toBeVisible();
  }
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("account reconciliation explains the whole account in metric details", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    data.selected.pnl = {
      ...data.selected.pnl,
      value: "12345",
      method: "source_account_reconciliation",
    };
    return Promise.resolve(response(data));
  });
  setup();
  const card = await screen.findByRole("region", { name: "Результат периода" });
  expect(card).toHaveTextContent("+123 ₽");
  const footer = screen.getByText("Подробнее о данных", { exact: true }).closest("details")!;
  const explanation = within(footer).getByText(/Результат всего счёта за указанные даты/);
  expect(explanation).not.toBeVisible();
  fireEvent.click(screen.getByText("Подробнее о данных", { exact: true }));
  fireEvent.click(within(footer).getByLabelText("Подробнее: Результат периода"));
  expect(explanation).toBeVisible();
  expect(explanation).toHaveTextContent("денежный остаток и операции счёта");
  expect(within(card).queryByText(/Результат бумаги/)).not.toBeInTheDocument();
});

test("pins CLOSED default in URL and loads trades only on expansion", async () => {
  const calls = install();
  setup();
  await screen.findByRole("region", { name: "Результат периода" });
  expect(screen.getByTestId("location")).toHaveTextContent("start=2030-04-30&end=2030-05-31");
  expect(calls.filter((c) => c.includes("/instrument?"))).toHaveLength(0);
  expect(screen.queryByRole("region", { name: "За всю историю" })).toBeNull();
  fireEvent.click(
    within(screen.getByRole("table", { name: "Бумаги за период" })).getByRole("button", {
      name: /Горизонт — проданная/,
    }),
  );
  await screen.findByText("Продажа");
  expect(screen.getByText("Количество: 10 → 0")).toBeVisible();
  expect(calls.filter((c) => c.includes("/instrument?"))).toHaveLength(1);
  fireEvent.change(screen.getByRole("combobox", { name: "Тип" }), { target: { value: "bond" } });
  expect(
    within(screen.getByRole("table", { name: "Бумаги за период" })).queryByRole("button", {
      name: /Северные технологии/,
    }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Учебная облигация/ })).toBeVisible();
});

test.each(["contract", "interval", "endpoint"])(
  "detail rejects mismatched v2 %s",
  async (mismatch) => {
    install((url) => {
      if (!url.pathname.endsWith("instrument")) return;
      const d = detailFixture("source:SYNTH-A", may, "RU000A000002");
      if (mismatch === "interval") d.analysis.opening_date = "2000-01-01";
      if (mismatch === "endpoint") d.analysis.closing.date = "2000-01-01";
      return Promise.resolve(
        response(
          mismatch === "contract"
            ? { ...d, analysis: { ...d.analysis, contract_version: "unknown" } }
            : d,
        ),
      );
    });
    setup();
    fireEvent.click(
      await within(await screen.findByRole("table", { name: "Бумаги за период" })).findByRole(
        "button",
        { name: /Горизонт — проданная/ },
      ),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось загрузить детали");
    expect(
      screen.queryByRole("heading", { name: "Мой результат за период, ₽" }),
    ).not.toBeInTheDocument();
  },
);

test("slow monthly requests announce once per selection without fetching or moving focus", async () => {
  vi.useFakeTimers();
  try {
    const pending: ((response: Response) => void)[] = [];
    install((url) =>
      url.pathname.endsWith("overview")
        ? new Promise((resolve) => pending.push(resolve))
        : undefined,
    );
    const { unmount } = setup(
      `/v2/returns/account?scope=source:SYNTH-A&start=${may.start}&end=${may.end}`,
    );
    const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    const slow = /Загрузка идёт дольше обычного/;
    await advance(20);
    const other = screen.getByRole("button", { name: "Учебный счёт Б" });
    other.focus();
    await advance(14_979);
    expect(screen.queryByText(slow)).toBeNull();
    expect(screen.getByText("Обычно до 15 секунд.")).toBeVisible();
    await advance(1);
    expect(screen.getByText(slow).closest('[role="status"]')).toHaveAttribute(
      "aria-live",
      "polite",
    );
    expect(screen.getByText(slow).closest('[aria-busy="true"]')).toBeNull();
    expect(screen.queryByText("Обычно до 15 секунд.")).toBeNull();
    expect(other).toHaveFocus();
    expect(pending).toHaveLength(1);
    fireEvent.click(other);
    await advance(20);
    expect(screen.queryByText(slow)).toBeNull();
    await act(async () => pending[0](response(overviewFixture())));
    await advance(15_000);
    expect(screen.getByText(slow)).toBeVisible();
    expect(pending).toHaveLength(2);
    choosePeriod("2030-03-31", "2030-04-29");
    await advance(20);
    expect(screen.queryByText(slow)).toBeNull();
    expect(pending).toHaveLength(3);
    await act(async () => pending[2](response({}, 503)));
    await advance(15_100);
    expect(screen.queryByText(slow)).toBeNull();
    expect(screen.getByRole("alert")).toHaveTextContent("Не удалось загрузить");
    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await advance(20);
    expect(pending).toHaveLength(4);
    expect(screen.getByText("Обычно до 15 секунд.")).toBeVisible();
    unmount();
    await advance(15_000);
    expect(pending).toHaveLength(4);
  } finally {
    vi.useRealTimers();
  }
});

test("late account response cannot populate the new scope; error hides cached financial results", async () => {
  let resolveA: (r: Response) => void = () => {};
  let fail = false;
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    if (fail) return Promise.resolve(response({}, 503));
    if (url.searchParams.get("scope") === "source:SYNTH-A")
      return new Promise((resolve) => {
        resolveA = resolve;
      });
  });
  setup();
  await waitFor(() =>
    expect(screen.getByRole("button", { name: /^Учебный счёт А$/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    ),
  );
  fireEvent.click(screen.getByRole("button", { name: /^Учебный счёт Б$/ }));
  const result = await screen.findByRole("region", { name: "Результат периода" });
  expect(result).toHaveTextContent("−1 750 ₽");
  await act(async () => resolveA(response(overviewFixture())));
  expect(result).toHaveTextContent("−1 750 ₽");
  fail = true;
  fireEvent.click(screen.getByRole("button", { name: "Обновить" }));
  await screen.findByRole("alert");
  expect(screen.queryByRole("region", { name: "Результат периода" })).not.toBeInTheDocument();
  expect(screen.queryByText("Подробнее о данных")).toBeNull();
});

test("legacy bond deep link preserves exact account and month", async () => {
  install();
  setup("/v2/capital/monthly-returns?source_account=SYNTH-B&bond_period=2030-04-01#bond-slice");
  await screen.findByRole("region", { name: "Результат периода" });
  expect(screen.getByTestId("location")).toHaveTextContent(
    "scope=source%3ASYNTH-B&start=2030-03-31&end=2030-04-30",
  );
});

test("mismatched server account/period is an error, never a numeric fallback", async () => {
  install((url) =>
    url.pathname.endsWith("overview")
      ? Promise.resolve(response(overviewFixture("source:WRONG")))
      : undefined,
  );
  setup();
  await screen.findByRole("alert");
  expect(screen.queryByRole("region", { name: "Результат периода" })).not.toBeInTheDocument();
});

test.each(["&bond_period=history", ""])(
  "legacy history link '%s' retains full dates and ISIN",
  async (selection) => {
    install();
    setup(
      `/v2/capital/monthly-returns?source_account=SYNTH-A${selection}&bond_isin=RU000A000002#bond-slice`,
    );
    await screen.findByText("Продажа");
    expect(screen.getByTestId("location")).toHaveTextContent("isin=RU000A000002");
    expect(screen.getByTestId("location")).toHaveTextContent("start=2030-03-31&end=2030-05-31");
    expect(screen.getByTestId("location")).toHaveTextContent("#returns-instruments");
  },
);

test("24 months keep an earlier selection visible after loading and period changes", async () => {
  install((url) => {
    if (url.pathname.endsWith("context")) return Promise.resolve(response(longHistoryContext));
    if (url.pathname.endsWith("overview"))
      return Promise.resolve(
        response(
          longHistoryOverview(url.searchParams.get("scope") ?? "", {
            start: url.searchParams.get("start") ?? "",
            end: url.searchParams.get("end") ?? "",
          }),
        ),
      );
  });
  setup();
  await screen.findByRole("region", { name: "Результат периода" });
  fireEvent.click(screen.getByRole("button", { name: "Более ранние месяцы" }));
  fireEvent.click(
    within(screen.getByRole("group", { name: "История результата в рублях" })).getByRole("button", {
      name: /янв.*2029/,
    }),
  );
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("end=2029-01-31"));
  await screen.findByRole("region", { name: "Результат периода" });
  const selectedBar = () =>
    within(screen.getByRole("group", { name: "История результата в рублях" })).getByRole("button", {
      name: /янв.*2029/,
    });
  expect(selectedBar()).toHaveAttribute("aria-pressed", "true");
  choosePeriod(longHistoryPeriods[12].start, longHistoryPeriods[12].end);
  await screen.findByRole("region", { name: "Результат периода" });
  choosePeriod(longHistoryPeriods[0].start, longHistoryPeriods[0].end);
  await screen.findByRole("region", { name: "Результат периода" });
  expect(selectedBar()).toHaveAttribute("aria-pressed", "true");
});

test("without CLOSED months source intervals remain selectable without silently selecting DRAFT", async () => {
  install((url) =>
    url.pathname.endsWith("context")
      ? Promise.resolve(response({ ...contextFixture, default_period: null, closed_periods: [] }))
      : undefined,
  );
  setup();
  await screen.findByText(/Закрытых месяцев пока нет/);
  await waitFor(() =>
    expect(screen.getByRole("button", { name: /^Учебный счёт А$/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    ),
  );
  // Flush post-context URL effects: source periods are offered for manual
  // selection, not silently adopted in place of a missing CLOSED default.
  await act(async () => {});
  expect(screen.getByTestId("location")).not.toHaveTextContent("start=");
  expect(screen.getByTestId("location")).not.toHaveTextContent("end=");
  expect(screen.queryByRole("region", { name: "Результат периода" })).not.toBeInTheDocument();
  expect(screen.getByText("Подробнее о данных").closest("details")).not.toHaveAttribute("open");
  choosePeriod(may.start, may.end);
  await screen.findByRole("region", { name: "Результат периода" });
});

test("account breakdown explains payouts above total using only the selected overview", async () => {
  const calls = install((url) => {
    if (!url.pathname.endsWith("overview")) return undefined;
    expect(url.searchParams.get("scope")).toBe("source:SYNTH-A");
    expect(url.searchParams.get("start")).toBe(may.start);
    expect(url.searchParams.get("end")).toBe(may.end);
    const value = overviewFixture();
    value.selected.pnl.value = "400";
    value.breakdown = {
      payouts_kopecks: "1500",
      price_and_trades_kopecks: "-800",
      commissions_kopecks: "100",
      paid_nkd_kopecks: "200",
      taxes_kopecks: "0",
      other_kopecks: "0",
      total_kopecks: "400",
      complete: true,
    };
    return Promise.resolve(response(value));
  });
  setup("/v2/returns/account?scope=source:SYNTH-A&start=2030-04-30&end=2030-05-31");
  await screen.findByRole("region", { name: "Результат периода" });
  fireEvent.click(screen.getAllByText("Из чего сложился результат", { exact: true })[0]);
  const region = within(screen.getByRole("region", { name: "Разложение результата" }));
  expect(region.getByText("+15 ₽")).toBeVisible();
  expect(region.getByText("+4 ₽")).toBeVisible();
  expect(region.getByText("Уплаченный НКД")).toBeVisible();
  expect(region.queryByText(/недостаточно/)).toBeNull();
  expect(calls.filter((call) => call.startsWith("/api/returns/overview?"))).toHaveLength(1);
  expect(
    calls.every(
      (call) => call === "/api/returns/context" || call.startsWith("/api/returns/overview?"),
    ),
  ).toBe(true);
});

test("available period rate stays visible independently of unavailable P&L and partial months", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const body = overviewFixture();
    body.selected.pnl.value = null;
    body.selected.rate = { ...body.selected.rate, value: "0.001259", unit: "fraction" };
    body.selected_available_months_total = {
      valuation_date: null,
      period: may,
      partial: true,
      pnl: body.selected.pnl,
      included: [],
      missing: [],
      covered_months: 0,
      total_months: 1,
    };
    return Promise.resolve(response(body));
  });
  setup();
  const result = await screen.findByRole("region", { name: "Результат периода" });
  expect(result).toHaveTextContent("+0,1%");
  expect(result).toHaveTextContent("0 из 1");
});

test("accepted net payments remain visible when the result and percentage are unavailable", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return undefined;
    const data = overviewFixture("portfolio", may);
    const exact = {
      value: "10440",
      reason_codes: ["whole_interval_coverage_unknown"],
      method: "known-booked-net-payouts",
      unit: "kopecks" as const,
      estimate: false,
    };
    return Promise.resolve(
      response({
        ...data,
        selected: {
          ...data.selected,
          pnl: { ...exact, value: null, method: "PERF04A" },
          rate: { ...exact, value: null, method: "twrr", unit: "percentage_points" },
          coupons: { ...exact, value: null },
          dividends: exact,
        },
        accepted_income: {
          net_kopecks: "10440",
          gross_kopecks: "12000",
          tax_kopecks: "1560",
          fees_kopecks: null,
          coupons_kopecks: null,
          dividends_kopecks: "10440",
          partial: true,
          reason_codes: ["whole_interval_coverage_unknown"],
          instruments: [
            {
              id: "1:1",
              account: "Учебный счёт",
              name: "Учебная акция",
              isin: "RU000A000001",
              net_kopecks: "10440",
              gross_kopecks: "12000",
              tax_kopecks: "1560",
              fees_kopecks: null,
              coupons_kopecks: null,
              dividends_kopecks: "10440",
            },
          ],
        },
        breakdown: null,
        selected_available_months_total: null,
        instruments: [],
      }),
    );
  });
  setup(`/v2/returns/account?scope=portfolio&start=${may.start}&end=${may.end}`);
  const payouts = await screen.findByRole("region", { name: "Разложение выплат" });
  expect(within(payouts).getByText(/покрытие периода частичное/)).toBeVisible();
  expect(within(payouts).getByText(/Учебная акция/)).toBeVisible();
  expect(screen.queryByRole("region", { name: "Результат периода" })).toBeNull();
  expect(screen.getByRole("region", { name: "Полученные дивиденды" })).toHaveTextContent("104 ₽");
  expect(within(payouts).queryByText("Оценка")).toBeNull();
});

test("compact instrument rows keep both server metrics and details retain the missing-evidence reason", async () => {
  install();
  setup();
  const section = await screen.findByRole("region", { name: "По инструментам" });
  const zero = within(section).getByRole("row", { name: /Равновесие/ });
  expect(zero).toHaveTextContent("0 ₽");
  expect(zero).toHaveTextContent("0,0%");
  const missing = within(section).getByRole("row", { name: /Учебная облигация/ });
  expect(missing).toHaveTextContent("—");
  expect(missing.querySelector("details")).toBeNull();
  fireEvent.click(screen.getByText("Подробнее о бумагах", { exact: true }));
  expect(screen.getByText("Не хватает стоимости на границе периода.")).toBeVisible();
});

test("true absence has one empty state; a pending read has a skeleton instead", async () => {
  let started = false;
  let finish: (response: Response) => void = () => {};
  install((url) =>
    url.pathname.endsWith("overview")
      ? new Promise((resolve) => {
          started = true;
          finish = resolve;
        })
      : undefined,
  );
  setup();
  await screen.findByRole("status", { name: "Загружаем доходность…" });
  expect(screen.queryByRole("region", { name: "Нет данных о доходности" })).toBeNull();
  await waitFor(() => expect(started).toBe(true));
  const data = overviewFixture();
  for (const row of [data.selected, ...data.history])
    for (const name of ["pnl", "rate", "coupons", "dividends"] as const)
      row[name] = { ...row[name], value: null, reason_codes: ["missing_endpoint"] };
  for (const row of data.history) {
    row.coupons.value = "0";
    row.dividends.value = "0";
  }
  data.all_history = null;
  data.available_months_total = null;
  data.selected_available_months_total = null;
  data.instruments = [];
  data.breakdown = null;
  data.accepted_income = null;
  await act(async () => finish(response(data)));
  const empty = await screen.findByRole("region", { name: "Нет данных о доходности" });
  expect(empty).not.toHaveTextContent("—");
  expect(empty).toHaveTextContent("Не хватает стоимости на границе периода.");
  expect(within(empty).getByRole("link", { name: "Открыть итог за всю историю" })).toHaveAttribute(
    "href",
    "/v2/returns?view=overview",
  );
  expect(screen.queryByRole("region", { name: "Результат по месяцам" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Лидеры и отстающие" })).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
});

test("a genuine zero remains a known monthly value rather than an empty screen", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    for (const name of ["pnl", "rate", "coupons", "dividends"] as const)
      data.selected[name] = { ...data.selected[name], value: name === "pnl" ? "0" : null };
    data.all_history = null;
    data.history = [];
    data.instruments = [];
    data.breakdown = null;
    return Promise.resolve(response(data));
  });
  setup();
  expect(await screen.findByRole("region", { name: "Результат периода" })).toHaveTextContent("0 ₽");
  expect(screen.queryByRole("region", { name: "Нет данных о доходности" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Полученные купоны" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Результат по месяцам" })).toBeNull();
});

test("known historical percentages stay in a visible table without an empty money chart", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    data.history = data.history.map((row) => ({
      ...row,
      pnl: { ...row.pnl, value: null },
      rate: { ...row.rate, value: "0.1" },
    }));
    return Promise.resolve(response(data));
  });
  setup();
  const history = await screen.findByRole("region", { name: "Результат по месяцам" });
  expect(within(history).queryByRole("group", { name: "История результата в рублях" })).toBeNull();
  expect(within(history).getByRole("table")).toBeVisible();
  expect(history).toHaveTextContent("+10,0%");
});

test("a partially known history preserves unknown month gaps and instrument identities", async () => {
  install((url) => {
    if (!url.pathname.endsWith("overview")) return;
    const data = overviewFixture();
    data.history[0] = {
      ...data.history[0],
      pnl: { ...data.history[0].pnl, value: null },
      rate: { ...data.history[0].rate, value: null },
    };
    data.instruments = data.instruments.map((row) => ({
      ...row,
      pnl: { ...row.pnl, value: null },
      rate: { ...row.rate, value: null },
      coupons: { ...row.coupons, value: null },
      dividends: { ...row.dividends, value: null },
    }));
    return Promise.resolve(response(data));
  });
  setup();
  const history = await screen.findByRole("region", { name: "Результат по месяцам" });
  const chart = within(history).getByRole("group", { name: "История результата в рублях" });
  expect(within(chart).getAllByRole("button")[0]).toHaveAttribute("title", "—");
  expect(screen.getByRole("region", { name: "По инструментам" })).toHaveTextContent(
    "Учебная облигация",
  );
  expect(screen.queryByRole("region", { name: "Лидеры и отстающие" })).toBeNull();
});

test("a direct accepted-account URL keeps its identity without offering accounts lacking source periods", async () => {
  install((url) =>
    url.pathname.endsWith("context")
      ? Promise.resolve(
          response({
            ...contextFixture,
            accounts: [
              ...contextFixture.accounts,
              { id: "account:1", label: "Сохранённый счёт", basis: "accepted" },
            ],
          }),
        )
      : undefined,
  );
  setup(`/v2/returns/account?scope=account:1&start=${may.start}&end=${may.end}`);
  await screen.findByRole("region", { name: "Результат периода" });
  const selector = screen.getByRole("group", { name: "Счета" });
  const selected = within(selector).getByRole("button", { name: "Сохранённый счёт" });
  expect(selected).toHaveAttribute("aria-pressed", "true");
  expect(selected).toBeDisabled();
  expect(within(selector).getByRole("button", { name: "Общий портфель" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
});
