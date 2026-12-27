import { queryOptions } from "@tanstack/react-query";
import { apiRequest } from "../../api/client";
import type { HistoricalResult, InstrumentAggregate, PositionRate } from "./cards";
import type { AccountLink, Metric, Period, Result } from "./model";

export type OverallAccount = {
  valuation_date: string | null;
  account_link?: AccountLink | null;
  scope: string;
  label: string;
  period: Period | null;
  result: Result | null;
  proof_status: "current" | "stale" | "absent" | "conflict";
  reason_codes: string[];
  instrument_count: number;
};
export type OverallInstrumentAccount = Pick<
  Result,
  | "pnl"
  | "rate"
  | "coupons"
  | "dividends"
  | "valuation_date"
  | "account_link"
  | "conditional_pnl"
  | "conditional_rate"
> & {
  canonical_account_id?: number | null;
  details_loaded: boolean;
  historical_result?: HistoricalResult | null;
  pnl_basis?: "clean_pnl" | "known_result" | null;
  simple_return?: PositionRate;
  realized_result?: Metric;
  unrealized_result?: Metric;
  current_value?: Metric;
  is_open?: boolean | null;
  position_reason_codes?: string[];
  xirr?: PositionRate;
  native_period?: boolean;
  period: Period | null;
  scope: string;
  label: string;
};
export type OverallInstrument = {
  aggregate?: InstrumentAggregate;
  isin: string;
  short_name?: string | null;
  name: string;
  kind: string | null;
  accounts: OverallInstrumentAccount[];
  reason_codes: string[];
};
export type MixedComponent = {
  id: string;
  category: "brokerage" | "iis" | "brokerage_iis" | "deposits" | "gold";
  label: string;
  selected: boolean;
  available: boolean;
  included: boolean;
  amount: Metric;
  interval: Period | null;
  period: Period | null;
  account_link?: AccountLink | null;
  valuation_date: string | null;
  coverage: {
    status: "supported" | "partial" | "unavailable" | "conflict";
    reason_codes: string[];
  };
  method: string;
  authority: "source_only" | "accepted_snapshot" | "owner_attestation";
  exclusion_reason: string | null;
};
export type MixedResult = {
  known_result: Metric;
  rate: Metric;
  selected_component_count: number;
  available_component_count: number;
  included_component_count: number;
  components: MixedComponent[];
  reason_codes: string[];
};
export type CouponIncome = {
  known_total: Metric;
  partial: true;
  selected_accounts: number;
  included_accounts: number;
  accounts: {
    valuation_date: string | null;
    account_link?: AccountLink | null;
    scope: string;
    label: string;
    period: Period | null;
    amount: Metric;
    proof_status: "current" | "stale" | "absent" | "conflict";
    included: boolean;
    exclusion_reason: string | null;
    reason_codes: string[];
  }[];
  reason_codes: string[];
};
export type GoldHistorySummary = {
  account_id: number;
  instrument_id: number;
  label: string;
  revision: number;
  amount_basis: "actual" | "derived";
  tax_treatment: "not_provided";
  source_kind: "owner_manual_gold_history";
  authority: "owner_attestation";
  currentness: "current" | "dependency_changed";
  period: Period | null;
  valuation_date: string | null;
  total_result: Metric;
  valuation_status: "draft" | "closed" | null;
  price_date: string | null;
  snapshot_date: string | null;
  price_carry_reason: string | null;
  confirmed_through: string | null;
  realized_result: Metric;
  unrealized_result: Metric;
  buy_amount: Metric;
  sale_amount: Metric;
  separate_fees: Metric;
  reason_codes: string[];
};
export type GoldTarget = { account_id: number; instrument_id: number; label: string };
export type AnnualReturn = {
  pnl: Metric;
  rate: Metric;
  excluded_fees_kopecks?: string | null;
  first_operation_date: string | null;
  valuation_date: string | null;
  weighted_holding_days: string | null;
  eligibility_basis: "capital_weighted_holding_days";
};

export type Overall = {
  annual_return?: {
    portfolio: AnnualReturn;
    accounts: (AnnualReturn & { scope: string })[];
  } | null;
  contract_version: "returns_overall_v2";
  mixed_result: MixedResult;
  coupon_income: CouponIncome;
  dividend_income: CouponIncome;
  overall: { pnl: Metric; rate: Metric; partial: true; reason_codes: string[] };
  source_accounts: OverallAccount[];
  instruments: OverallInstrument[];
  deposits: {
    interest: Metric;
    partial: true;
    periods: { period: Period; status: string; rows: number }[];
    reason_codes: string[];
  };
  gold: {
    targets?: GoldTarget[];
    histories?: GoldHistorySummary[];
    snapshots: {
      account_id: number;
      instrument_id: number;
      label: string;
      date: string;
      snapshot_date: string;
      price_source: string;
      price_carry_reason: string | null;
      quantity: string;
      market_value: Metric;
      cost_basis: Metric;
      unrealized_result: Metric;
      cost_return: Metric;
    }[];
    period_result: Metric;
    reason_codes: string[];
  };
  reason_codes: string[];
};
export async function getOverall(signal: AbortSignal, summaries = false): Promise<Overall> {
  const value = await apiRequest<Overall>(
    `/api/returns/overall${summaries ? "?include_instrument_summaries=true" : ""}`,
    { signal },
  );
  if (value.contract_version !== "returns_overall_v2") throw new Error("Return contract mismatch");
  return value;
}

export const overviewQuery = queryOptions({
  queryKey: ["returns", "overall", "summaries"],
  queryFn: ({ signal }) => getOverall(signal, true),
  staleTime: 5 * 60 * 1000,
});

export const headlineKey = ["returns", "home-summary"];

export function isUnfilteredOverviewParams(params: URLSearchParams) {
  return params.size === 0 || (params.size === 1 && params.get("view") === "overview");
}
export function accountHref(scope: string, period: Period | null) {
  const params = new URLSearchParams({ scope });
  if (period) {
    params.set("start", period.start);
    params.set("end", period.end);
  } else params.set("period", "history");
  return `/v2/returns/account?${params}`;
}
