import { render, screen, cleanup } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { CapitalChangeComponent, ReportingMonth } from "../../api/types";
import { rub, toKopecks } from "../../lib/money";
import { investmentResultsFixture } from "../../test/investmentResultsFixture";
import { capitalClassPrices } from "./capitalClassPrices";
import { CapitalPriceBars } from "./CapitalPriceBars";

afterEach(cleanup);

const month: ReportingMonth = {
  id: 91,
  year: 2031,
  month: 7,
  status: "closed",
  snapshot_date: "2031-07-31",
  source: "manual",
};
function inputs() {
  const data = investmentResultsFixture({ reportingMonthId: month.id });
  data.snapshot_date = month.snapshot_date;
  const market: CapitalChangeComponent = {
    amount: rub("-18600"),
    known_subtotal: rub("-18600"),
    reason_codes: [],
    items: [1, 2].map((account_id) => ({
      account_id,
      instrument_id: null,
      reason_codes: [],
      amount: rub(account_id === 1 ? "-13800" : "-4800"),
    })),
  };
  return { data, market };
}

it("replaces one confirmed market amount with exact price contributions without adding payouts", () => {
  const { data, market } = inputs();
  const values = capitalClassPrices(month, market, data);
  expect(values?.split).toBe(true);
  expect(values?.parts.map((p) => p.amount.amount)).toEqual(["-8800.00", "-9800.00"]);
  const start = 123456789012345678n,
    personalAndIncome = 19993n,
    gold = -188n,
    unexplained = -39n;
  if (!values || !market.amount) throw new Error("expected confirmed class amounts");
  const combined = start + personalAndIncome + gold + unexplained + toKopecks(market.amount.amount);
  const contributions = values.parts.reduce((total, p) => total + toKopecks(p.amount.amount), 0n);
  expect(start + personalAndIncome + gold + unexplained + contributions).toEqual(combined);
});
it("keeps offsets on different accounts from accidentally proving the split", () => {
  const { data, market } = inputs();
  market.items[0].amount = rub("-13800.01");
  market.items[1].amount = rub("-4799.99");
  expect(capitalClassPrices(month, market, data)?.split).toBe(false);
});
it("labels partial prices when an entire account or its source is missing", () => {
  const { data, market } = inputs();
  const window = data.windows[0];
  window.reason_codes.push("month_instrument_results_unavailable");
  expect(capitalClassPrices(month, market, data)).toMatchObject({ split: false, partial: true });
  window.reason_codes = [];
  window.positions = window.positions?.filter((p) => p.account_id !== 2);
  expect(capitalClassPrices(month, market, data)).toMatchObject({ split: false, partial: true });
});
it("shows class prices for comparison when the account change is unknown", () => {
  const { data, market } = inputs();
  market.amount = null;
  market.items[1].amount = null;
  const values = capitalClassPrices(month, market, data);
  if (!values) throw new Error("expected separate class amounts");
  expect(values.split).toBe(false);
  render(<CapitalPriceBars {...values} />);
  expect(screen.getByText("Акции")).toBeVisible();
  expect(screen.getByText("Облигации")).toBeVisible();
  expect(screen.getByText(/не прибавляются/)).toBeVisible();
});
it("never turns an unknown price into a zero or mixes a different scope or month", () => {
  const { data, market } = inputs();
  const positions = data.windows[0].positions;
  if (!positions) throw new Error("expected fixture positions");
  for (const p of positions.filter((p) => p.asset_class === "stock")) {
    p.totals.price_change.known_kopecks = null;
    p.totals.price_change.coverage = "unavailable";
  }
  const values = capitalClassPrices(month, market, data);
  expect(values?.parts.map((p) => p.key)).toEqual(["bond"]);
  expect(values?.split).toBe(false);
  expect(values?.partial).toBe(true);
  data.windows[0].period.start = "2031-06-29";
  expect(capitalClassPrices(month, market, data)).toBeNull();
  expect(capitalClassPrices({ ...month, id: 90 }, market, data)).toBeNull();
});
