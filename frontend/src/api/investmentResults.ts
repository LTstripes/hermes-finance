import { queryOptions } from "@tanstack/react-query";
import { apiRequest } from "./client";
import type { ReturnPeriod } from "./returnAccount";

export type InvestmentMonths = 1 | 3 | 12;
export type InvestmentAssetClass = "stock" | "bond" | "other" | "deposit" | "gold";
export type InvestmentAmount = {
  known_kopecks: string | null;
  coverage: "complete" | "partial" | "unavailable" | "not_applicable";
  estimate: boolean;
  reason_codes: string[];
};
export type InvestmentTotals = {
  result: InvestmentAmount;
  payouts: InvestmentAmount;
  price_change: InvestmentAmount;
};
export type InvestmentPosition = {
  id: string;
  label: string;
  asset_class: InvestmentAssetClass;
  account: string;
  scope: string;
  account_id: number | null;
  instrument_id: number | null;
  snapshot_id: number | null;
  isin: string | null;
  closed: boolean | null;
  period: ReturnPeriod | null;
  valuation_date: string | null;
  price_date: string | null;
  method: "clean_instrument_return_v1" | "deposit_received_interest" | "clean_gold_history";
  totals: InvestmentTotals;
  excluded_result?: { amount_kopecks: string; included: false; reason_codes: string[] } | null;
  components: Partial<
    Record<
      | "observed_coupons"
      | "observed_dividends"
      | "booked_coupons"
      | "booked_dividends"
      | "interest"
      | "realized"
      | "unrealized",
      string | null
    >
  >;
};
export type InvestmentBreakdown = {
  id: string;
  label: string;
  position_ids: string[];
  totals: InvestmentTotals;
};
export type InvestmentSign = "positive" | "negative" | "zero" | "unknown";
export type InvestmentInstrument = InvestmentBreakdown & {
  sign: InvestmentSign;
  rank_eligible: boolean;
  closed: boolean | null;
};
export type InvestmentContribution = { id: string; label: string; amount_kopecks: string };
export type InvestmentWindow = {
  months: InvestmentMonths;
  period: ReturnPeriod;
  missing_closed_months: string[];
  reason_codes: string[];
  totals: InvestmentTotals;
  class_results: Partial<Record<InvestmentAssetClass, InvestmentAmount>>;
  sign_counts: Record<InvestmentSign, number>;
  leaders: InvestmentContribution[];
  others: { amount_kopecks: string | null; count: number; unranked_count: number };
  positions?: InvestmentPosition[] | null;
  classes?: InvestmentBreakdown[] | null;
  accounts?: InvestmentBreakdown[] | null;
  instruments?: InvestmentInstrument[] | null;
};
export type InvestmentResults = {
  contract_version: "investment_results_v1";
  reporting_month_id: number;
  snapshot_date: string;
  currency: "RUB";
  unit: "integer_kopecks";
  windows: InvestmentWindow[];
};

export type InvestmentSelection = {
  reportingMonthId: number;
  months?: readonly InvestmentMonths[];
  view?: "summary" | "detail";
  scopes?: readonly string[];
  assetClasses?: readonly InvestmentAssetClass[];
};

export const investmentResultsKey = ["returns", "investment-results"] as const;

export function investmentResultsQuery(selection: InvestmentSelection) {
  const { reportingMonthId, months = [1, 12], view = "detail", scopes, assetClasses } = selection;
  const params = new URLSearchParams({ reporting_month_id: String(reportingMonthId), view });
  for (const value of months) params.append("months", String(value));
  for (const value of scopes ?? []) params.append("scope", value);
  for (const value of assetClasses ?? []) params.append("asset_class", value);
  const query = params.toString();
  return queryOptions({
    queryKey: [...investmentResultsKey, query],
    queryFn: async ({ signal }) => {
      const data = await apiRequest<InvestmentResults>(`/api/returns/investment-results?${query}`, {
        signal,
      });
      if (
        data.contract_version !== "investment_results_v1" ||
        data.reporting_month_id !== reportingMonthId ||
        data.unit !== "integer_kopecks" ||
        data.currency !== "RUB" ||
        data.windows.length !== months.length ||
        data.windows.some((window, index) => window.months !== months[index])
      )
        throw new Error("Investment results contract mismatch");
      return data;
    },
  });
}
