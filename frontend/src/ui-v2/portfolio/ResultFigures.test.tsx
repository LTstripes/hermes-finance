import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type {
  CapitalCoverage,
  InvestmentAssetClass,
  InvestmentWindow,
} from "../../api/investmentResults";
import { investmentResultsFixture } from "../../test/investmentResultsFixture";
import { matchingRates, ResultFigures } from "./ResultFigures";

function fixture() {
  const window = investmentResultsFixture({ reportingMonthId: 11, months: [1] }).windows[0];
  const positions = window.positions ?? [];
  const period = window.period;
  const data = {
    period,
    performance: {
      period,
      account_ids: [2, 1],
      twrr: { value: "-0.01", reason: null },
      xirr: { value: "0.137", reason: null },
      pnl_kopecks: null,
      estimate: false,
    },
    scopes: [1, 2, 3].map((account_id) => ({ id: `account:${account_id}`, account_id })),
    classes: (window.classes ?? []).map(({ id }) => ({
      id: id as InvestmentAssetClass,
      items: positions.filter((row) => row.asset_class === id),
    })),
  };
  window.capital_coverage = {
    valuation_date: period.end,
    covered_kopecks: "20000",
    total_kopecks: "100000",
    reason: null,
    share_percent: "20.00",
    bound: null,
    parts: positions.map((row, i) => ({
      position_id: row.id,
      value_kopecks: ["20000", "80000"][i] ?? "0",
      status: i === 0 ? "included" : i === 1 ? "partial" : "closed",
    })),
  };
  return { window, data };
}

it("matches actual accounts, dates and positions independently of catalogue order", () => {
  const { window, data } = fixture();
  const matches = () => matchingRates(data, window, "");
  expect(matches()).toBe(data.performance);
  expect(
    matchingRates({ ...data, performance: { ...data.performance, account_ids: null } }, window, ""),
  ).toBeNull();
  const legacy = matchingRates(
    { ...data, performance: { ...data.performance, account_ids: undefined } },
    window,
    "",
  );
  expect(legacy?.xirr).toEqual(data.performance.xirr);
  expect(legacy?.twrr.value).toBeNull();
  for (const ids of [[1], [1, 2, 3], [1, 1], [1, 3], []]) {
    data.performance.account_ids = ids;
    expect(matches()).toBeNull();
  }
  data.performance.account_ids = [1, 2];
  data.performance.period = { ...window.period, start: "2031-10-30" };
  expect(matches()).toBeNull();
  data.performance.period = window.period;
  const item = data.classes[0].items[0];
  data.classes[0].items[0] = { ...item, id: "different" };
  expect(matches()).toBeNull();
  data.classes[0].items[0] = { ...item, period: { ...window.period, end: "2031-11-29" } };
  expect(matches()).toBeNull();
});

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ??= function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function () {
    this.open = false;
  };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function draw(window: InvestmentWindow, data: unknown) {
  const fetch = vi.fn(async (url: string) =>
    Response.json(url.includes("mode=broker") ? { statement_month: null } : data),
  );
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <ResultFigures window={window} account="">
          {null}
        </ResultFigures>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return fetch;
}

it.each(["snapshot_return_quantity_conflict", "accepted_quantity_mismatch"])(
  "withholds both rates despite matching dates and account IDs for %s",
  async (reason) => {
    const { window, data } = fixture();
    const row = window.positions?.[0];
    if (!row) throw new Error("Expected a position");
    row.totals.result.reason_codes = [reason];
    expect(matchingRates(data, window, "")).toBeNull();
    row.totals.result.reason_codes = [];
    window.totals.result.reason_codes = [reason];
    draw(window, data);
    await screen.findByText("Нужно сверить количество бумаг");
    const rate = screen.getByRole("button", { name: /TWRR/ });
    expect(rate).not.toHaveTextContent("%");
    fireEvent.click(rate);
    const panel = screen.getByRole("dialog");
    expect(panel).not.toHaveTextContent("%");
    expect(panel).toHaveTextContent("Нужно сверить количество бумаг");
  },
);

it("distinguishes a composition conflict from a gap in income evidence", () => {
  const { window, data } = fixture();
  const coverage = window.capital_coverage;
  if (!coverage) throw new Error("Expected coverage");
  window.totals.result.coverage = "partial";
  window.totals.result.reason_codes = ["booked_income_incomplete"];
  expect(matchingRates(data, window, "")).toBe(data.performance);
  coverage.reason = "conflict";
  expect(matchingRates(data, window, "")).toBeNull();
  coverage.reason = "date_mismatch";
  coverage.parts[1].status = "conflict";
  expect(matchingRates(data, window, "")).toBeNull();
});

it.each([
  ["statement", "из выписок"],
  ["snapshot", "из закрытых отчётов"],
])("shows the %s rate basis, both conflicting marks and no share", async (basis, label) => {
  const { window, data } = fixture();
  const coverage = window.capital_coverage;
  if (!coverage) throw new Error("Expected coverage");
  coverage.reason = "valuation_mismatch";
  coverage.share_percent = coverage.covered_kopecks = coverage.total_kopecks = null;
  Object.assign(coverage.parts[2], {
    basis: "snapshot",
    status: "valuation_mismatch",
    value_kopecks: "90000",
    return_value_kopecks: "11000",
  });
  Object.assign(data.performance, { security_basis: basis });
  draw(window, data);
  const rate = await screen.findByRole("button", { name: /TWRR.*XIRR годовых/ });
  expect(rate).toHaveTextContent(label);
  expect(rate).toHaveTextContent(/13,7\s*%/);
  const share = screen.getByRole("button", { name: /Доля вложений/ });
  expect(share).toHaveTextContent("Оценки в отчёте и выписке различаются");
  expect(share).not.toHaveTextContent("%");
  fireEvent.click(share);
  const detail = screen.getByRole("dialog");
  expect(detail).toHaveTextContent(/В закрытом отчёте\s*900 ₽/);
  expect(detail).toHaveTextContent(/В выписке для результата\s*110 ₽/);
  expect(detail).not.toHaveTextContent("%");
});

it("presents exact period TWRR, annual XIRR and value coverage separately", async () => {
  const { window, data } = fixture();
  const fetch = draw(window, data);
  const rate = await screen.findByRole("button", { name: /TWRR.*XIRR годовых/ });
  expect(rate).toHaveTextContent(/−1([,.]0)?\s*%/);
  expect(rate).toHaveTextContent("31.10.2031 — 30.11.2031");
  expect(rate).toHaveTextContent(/XIRR годовых 13,7\s*%/);
  expect(rate).toHaveTextContent("Это не прогноз.");
  const coverage = screen.getByRole("button", { name: /Доля вложений/ });
  expect(coverage).toHaveTextContent("30.11.2031 · 20 %");
  fireEvent.click(coverage);
  const detail = screen.getByRole("dialog");
  expect(detail).toHaveTextContent("200 ₽");
  expect(detail).toHaveTextContent("1 000 ₽");
  expect(detail).toHaveTextContent("Известна часть результата");
  expect(detail).toHaveTextContent("Закрыта к концу периода");
  expect(detail).toHaveTextContent("Свободные деньги и долги исключены");
  expect(within(detail).getAllByText(/Север/)).toHaveLength(2);
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("retains an observed zero TWRR without XIRR and keeps missing values out of percentages", async () => {
  const { window, data } = fixture();
  const missing: Partial<CapitalCoverage> = {
    covered_kopecks: null,
    total_kopecks: null,
    share_percent: null,
    reason: "date_mismatch",
  };
  Object.assign(window.capital_coverage ?? {}, missing);
  Object.assign(data.performance.twrr, { value: "0" });
  Object.assign(data.performance.xirr, { value: null, reason: "xirr_root" });
  draw(window, data);
  const rate = await screen.findByRole("button", { name: /TWRR.*0([,.]0)?\s*%/ });
  expect(rate).not.toHaveTextContent("XIRR");
  const coverage = screen.getByRole("button", { name: /Доля вложений/ });
  expect(coverage).toHaveTextContent("Даты оценок не совпадают");
  expect(coverage).not.toHaveTextContent("%");
});

it("names a missing expected account and does not infer full coverage from the visible rows", async () => {
  const { window, data } = fixture();
  Object.assign(window.capital_coverage ?? {}, {
    reason: "incomplete_scope",
    missing_accounts: ["Брокерский счёт"],
    total_kopecks: null,
    covered_kopecks: null,
    share_percent: null,
  });
  draw(window, data);
  const share = screen.getByRole("button", { name: /Доля вложений/ });
  expect(share).not.toHaveTextContent("%");
  fireEvent.click(share);
  const panel = screen.getByRole("dialog");
  expect(panel).toHaveTextContent(/Без подтверждённой стоимости на эту дату — Брокерский счёт/);
  expect(panel).not.toHaveTextContent("%");
});

it("withholds rates for an extra account and coverage for a different date", async () => {
  const { window, data } = fixture();
  data.performance.account_ids.push(3);
  Object.assign(window.capital_coverage ?? {}, { valuation_date: "2031-11-29" });
  draw(window, data);
  await screen.findByText("Не совпадают состав или даты расчёта");
  expect(
    screen.getByRole("region", { name: "Главные показатели доходности" }),
  ).not.toHaveTextContent("%");
});

it("shows the annual rate alone when exact TWRR has a gap and explains the cause in details", async () => {
  const { window, data } = fixture();
  Object.assign(data.performance.twrr, { value: null, reason: "flow_valuations" });
  draw(window, { ...data, rate: "0.42", rate_method: "modified_dietz" });
  const rate = await screen.findByRole("button", { name: /XIRR годовых/ });
  expect(rate).toHaveTextContent("TWRR за период недоступна");
  expect(rate).not.toHaveTextContent("42");
  fireEvent.click(rate);
  const detail = screen.getByRole("dialog");
  expect(within(detail).getAllByText(/Нужна стоимость активов в момент ввода/)).toHaveLength(1);
});
