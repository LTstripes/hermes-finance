import { cleanup, render, screen } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test } from "vitest";
import { PortfolioRates, type SelectedRates } from "./PortfolioRates";

afterEach(cleanup);

const period = { start: "2030-01-31", end: "2032-01-31" };
const missing = { value: null, reason: "membership" };
const zero = { value: "0", reason: null };
const daily: NonNullable<SelectedRates["daily_twrr"]> = {
  method: "daily_twrr",
  status: "estimated",
  value: "0.02345",
  reason: null,
  account_count: 1,
  warnings: [],
  flow_dates: [],
  priced_dates: [],
  missing_date: null,
  missing_account_id: null,
  gifts_kopecks: "0",
  net_funding_kopecks: "0",
};
const link = () => screen.queryByRole("link", { name: "Проверить состав счетов" });

function show(overrides: Partial<SelectedRates>, filters = "") {
  const data: SelectedRates = {
    period,
    xirr: missing,
    twrr: { value: null, reason: "membership_history" },
    membership_review: { scope: "portfolio", account_ids: [2, 3] },
    estimate: false,
    pnl_kopecks: null,
    ...overrides,
  };
  render(
    <MemoryRouter initialEntries={[`/v2/returns?view=portfolio${filters}`]}>
      <PortfolioRates data={data} />
    </MemoryRouter>,
  );
}

test("discloses an excluded fee for inception P&L even when a rate is unavailable", () => {
  show({ pnl_kopecks: "1000", excluded_fees_kopecks: "51" });
  expect(screen.getByText(/отдельно списанные комиссии/)).toHaveTextContent(
    "(+0,51 ₽). В календаре показан результат после списаний.",
  );
});

test("shows the daily period estimate without upgrading exact TWRR or echoing the same gap", () => {
  show({ daily_twrr: daily });
  expect(screen.queryByText(/отдельно списанные комиссии/)).toBeNull();
  expect(screen.getByText("≈ 2,35%")).toBeVisible();
  expect(screen.getByText("Дневная TWRR · оценка")).toBeVisible();
  expect(screen.getAllByText(/Для XIRR и точной TWRR/)).toHaveLength(1);
  expect(screen.getByText(/Оценка по стоимости/)).toBeVisible();
  expect(screen.getAllByText("—")).toHaveLength(1);
});

test("explains gifts and same-day pricing and shows an estimated zero", async () => {
  show({
    daily_twrr: {
      ...daily,
      value: "0",
      gifts_kopecks: "100",
      warnings: [
        "source_control_mismatch",
        "assumed_flow",
        "source_sections_not_financially_accepted",
      ],
      net_funding_kopecks: "10000",
      flow_dates: ["2030-02-15"],
      priced_dates: ["2030-02-15"],
    },
  });
  expect(screen.getByText("≈ 0,00%")).toBeVisible();
  await userEvent.click(screen.getByLabelText("Подробнее: Дневная TWRR · оценка"));
  expect(screen.getByText(/подарки брокера/)).toBeVisible();
  expect(screen.getByText(/Контрольные суммы/)).toBeVisible();
  expect(screen.getByText(/назначению платежа/)).toBeVisible();
  expect(screen.getByText(/разделов выписки/)).toBeVisible();
  expect(screen.getByText(/15.02.2030/)).toBeVisible();
});

test("keeps the exact result and never borrows an estimate from a missing period", () => {
  show({ twrr: zero, daily_twrr: daily });
  expect(screen.queryByText("Дневная TWRR · оценка")).toBeNull();
  expect(screen.getByText("TWRR за период")).toBeVisible();
  cleanup();
  show({ period: null, daily_twrr: daily });
  expect(screen.queryByText("≈ 2,35%")).toBeNull();
});

test("names the first missing close without manufacturing a rate", () => {
  show({
    daily_twrr: {
      ...daily,
      status: "unavailable",
      value: null,
      reason: "missing_price",
      missing_date: "2030-02-15",
    },
  });
  expect(screen.getByText(/котировки закрытия на 15.02.2030/)).toBeVisible();
  expect(screen.getAllByText("—")).toHaveLength(2);
});

test("shares a membership gap and opens the actual interval without guessing a portfolio account", () => {
  show({});
  expect(screen.getAllByText(/определить состав счетов/)).toHaveLength(1);
  expect(screen.getAllByText("—")).toHaveLength(2);
  const url = new URL((link() as HTMLAnchorElement).href);
  expect(url.pathname).toBe("/v2/returns/account");
  expect(url.hash).toBe("#performance-preparation");
  expect(Object.fromEntries(url.searchParams)).toEqual({
    ...period,
    scope: "portfolio",
    diagnostics: "performance",
    prepare_reason: "membership_history",
    portfolio_selection: "view=portfolio",
  });
});

test("retains both causes, a single diagnosed account and only the portfolio filters", () => {
  const filters =
    "&mode=custom&scope=account%3A3&scope=source%3Aexample&start=2030-01-31&end=2032-01-31";
  show(
    {
      membership_review: { scope: "account", account_ids: [3] },
      twrr: { value: null, reason: "flow_valuations" },
    },
    `${filters}&unknown=ignore`,
  );
  const params = new URL((link() as HTMLAnchorElement).href).searchParams;
  expect(params.get("scope")).toBe("account:3");
  expect(params.get("prepare_account")).toBe("3");
  expect(params.get("portfolio_selection")).toBe(`view=portfolio${filters}`);
  expect(screen.getByText(/определить состав счетов/)).toBeVisible();
  expect(screen.getByText(/в момент ввода/)).toBeVisible();
});

test("keeps an estimated real zero and explains each rate on demand", async () => {
  const user = userEvent.setup();
  show({ xirr: zero, estimate: true, membership_review: { scope: "portfolio", account_ids: [3] } });
  expect(screen.getByText(/≈ 0/)).toBeVisible();
  expect(screen.getByText("—")).toBeVisible();
  expect(link()).toHaveAttribute("href", expect.stringContaining("prepare_account=3"));
  await user.click(screen.getByLabelText("Подробнее: XIRR годовых"));
  expect(screen.getByText(/с учётом дат и сумм вводов и выводов/)).toBeVisible();
  await user.click(screen.getByLabelText("Подробнее: TWRR за период"));
  expect(screen.getByText(/без влияния внешних денежных потоков/)).toBeVisible();
});

test.each<Partial<SelectedRates>>([
  { membership_review: null },
  { period: null },
  { period: { ...period, end: "2031-01-31" } },
  { xirr: zero, twrr: zero },
  { xirr: zero, twrr: { value: null, reason: "external_flows" } },
  { membership_review: { scope: "account", account_ids: [1, 2] } },
])("omits the action without an applicable review: %j", (data) => {
  show(data, "&start=2030-01-31&end=2032-01-31");
  expect(link()).toBeNull();
});
