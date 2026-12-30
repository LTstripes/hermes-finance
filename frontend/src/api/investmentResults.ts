import { queryOptions } from "@tanstack/react-query";
import { apiRequest } from "./client";
import { readInvestmentPart } from "./investmentBatch";
import type { ReturnPeriod } from "./returnAccount";
import type { ReportingMonth } from "./types";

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
export type InvestmentIncomeSource = {
  known_kopecks: string | null;
  count: number | null;
  first: string | null;
  last: string | null;
  months: number | null;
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
  credits?:
    | {
        line: number;
        date: string;
        kind: "coupon" | "dividend";
        amount_kopecks: string;
        booked: boolean;
      }[]
    | null;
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
  archived?: boolean;
};
export type InvestmentContribution = { id: string; label: string; amount_kopecks: string };
type MissingValue =
  | "missing_value"
  | "date_mismatch"
  | "conflict"
  | "bond_basis"
  | "valuation_mismatch";
export type CapitalCoverage = {
  valuation_date: string;
  covered_kopecks: string | null;
  total_kopecks: string | null;
  share_percent: string | null;
  bound: "lt" | "gt" | null;
  reason: MissingValue | "no_positions" | "zero_base" | "incomplete_scope" | null;
  missing_accounts?: string[];
  parts: {
    position_id: string;
    value_kopecks: string | null;
    basis?: "snapshot" | "statement" | null;
    return_value_kopecks?: string | null;
    status: MissingValue | "closed" | "included" | "partial" | "estimate" | "missing_result";
  }[];
};
export type InvestmentWindow = {
  months: InvestmentMonths;
  period: ReturnPeriod;
  missing_closed_months: string[];
  income_sources?: Partial<Record<"statement" | "booked" | "deposit", InvestmentIncomeSource>>;
  reason_codes: string[];
  totals: InvestmentTotals;
  class_results: Partial<Record<InvestmentAssetClass, InvestmentAmount>>;
  sign_counts: Record<InvestmentSign, number>;
  archived_counts?: Record<InvestmentSign, number>;
  leaders: InvestmentContribution[];
  others: { amount_kopecks: string | null; count: number; unranked_count: number };
  capital_coverage?: CapitalCoverage | null;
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

function confirmWindows(data: InvestmentResults, id: number, months: readonly InvestmentMonths[]) {
  if (
    data.contract_version !== "investment_results_v1" ||
    data.reporting_month_id !== id ||
    data.unit !== "integer_kopecks" ||
    data.currency !== "RUB" ||
    data.windows.length !== months.length ||
    data.windows.some((window, index) => window.months !== months[index])
  )
    throw new Error("Investment results contract mismatch");
}

export function investmentResultsQuery(selection: InvestmentSelection) {
  const { reportingMonthId, months = [1, 12], view = "detail", scopes, assetClasses } = selection;
  const params = new URLSearchParams({ reporting_month_id: String(reportingMonthId), view });
  for (const value of months) params.append("months", String(value));
  for (const value of scopes ?? []) params.append("scope", value);
  for (const value of assetClasses ?? []) params.append("asset_class", value);
  const query = params.toString();
  return queryOptions({
    queryKey: [...investmentResultsKey, query],
    queryFn: async ({ client, signal }) => {
      const path = `/api/returns/investment-results?${query}`;
      const data =
        view === "detail" &&
        !scopes &&
        !assetClasses &&
        months.length === 2 &&
        months[0] === 1 &&
        months[1] === 12
          ? await readInvestmentPart<InvestmentResults>(
              client,
              "detail",
              path,
              signal,
              reportingMonthId,
            )
          : await apiRequest<InvestmentResults>(path, { signal });
      confirmWindows(data, reportingMonthId, months);
      return data;
    },
  });
}

export function monthlyResultsQuery(
  reports: Pick<ReportingMonth, "id" | "snapshot_date">[],
  { scopes, assetClasses, reportingMonthId, months }: InvestmentSelection,
) {
  const params = new URLSearchParams();
  for (const report of reports) params.append("reporting_month_id", String(report.id));
  for (const scope of scopes ?? []) params.append("scope", scope);
  for (const asset of assetClasses ?? []) params.append("asset_class", asset);
  const dates = reports.map((r) => r.snapshot_date);
  return queryOptions({
    queryKey: [...investmentResultsKey, "monthly", params.toString(), dates],
    enabled: reports.length > 0,
    retry: false,
    queryFn: async ({ client, signal }) => {
      const path = `/api/returns/investment-results/monthly?${params}`;
      const data =
        scopes?.length || assetClasses?.length
          ? await apiRequest<InvestmentResults[]>(path, { signal })
          : await readInvestmentPart<InvestmentResults[]>(
              client,
              "monthly",
              path,
              signal,
              months?.[0] === 12 ? reportingMonthId : undefined,
            );
      if (!Array.isArray(data) || data.length !== reports.length)
        throw new Error("Incomplete monthly results");
      return data.map((result, index) => {
        confirmWindows(result, reports[index].id, [1]);
        if (result.snapshot_date !== dates[index]) throw new Error("Mismatched snapshot");
        return result.windows[0];
      });
    },
  });
}
