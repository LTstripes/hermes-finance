import type { SpendingMonth } from "../api/spending";
import { rub } from "../lib/money";

/** Just the fields the Home comparison reads from the spending month. */
export function homeSpendingFixture(november = false) {
  const month = november ? "2031-11" : "2031-07";
  const total = rub(november ? "49500" : "52000");
  const sources = {
    included_sources: ["alfa_csv"] as SpendingMonth["included_sources"],
    has_manual: false,
    statement_account_count: 1,
  };
  return {
    ...sources,
    month,
    total,
    known_subtotal: total,
    loaded: true,
    partial: false,
    processing_count: 0,
    open_exceptions: { count: 0, excluded_count: 0, double_risk_count: 0 },
    has_statement: true,
    coverage: { from: `${month}-01`, to: november ? "2031-11-30" : "2031-07-31", full: true },
    comparison: {
      months: [{ ...sources, month: november ? "2031-10" : "2031-06", same_accounts: true }],
      delta_percent: "-4.00",
      average_total: rub(november ? "51562.50" : "54166.67"),
      unsettled: false,
      category_changes: [],
      same_accounts: null,
    },
  } satisfies Partial<SpendingMonth>;
}
