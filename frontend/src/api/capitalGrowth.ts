import { apiRequest } from "./client";
import type { CapitalCheck, MoneyValue } from "./types";

export type Contributions = {
  earned: MoneyValue;
  cashback: MoneyValue;
  other_income: MoneyValue;
  expenses: MoneyValue;
  personal_savings: MoneyValue;
  passive_income: MoneyValue;
  market: MoneyValue | null;
  gold: MoneyValue | null;
  assets_known: MoneyValue;
  valuation_difference: MoneyValue | null;
  unexplained: MoneyValue;
  debt_effect: MoneyValue;
};

export type Growth = {
  amounts: Contributions;
  limitations: string[];
  first_ahead: string | null;
};

export type GrowthPeriod = {
  start_date: string;
  end_date: string;
  start: MoneyValue;
  end: MoneyValue;
  change: MoneyValue;
  months: number;
  report: Growth;
  diary: Growth | null;
  seen_only_at_start: MoneyValue | null;
  seen_only_at_end: MoneyValue | null;
};

export type CapitalGrowth = {
  reporting_month_id: number;
  boundary: "gap" | "missing_snapshot" | "not_month_end" | "first_snapshot";
  points: GrowthPeriod[];
  windows: GrowthPeriod[];
  comparable_months: number;
  latest_reconciliation?: CapitalCheck | null;
};

export function getCapitalGrowth(reportId: number, signal: AbortSignal) {
  return apiRequest<CapitalGrowth>(
    `/api/analytics/capital-growth-history?reporting_month_id=${reportId}`,
    { method: "GET", signal },
  );
}
