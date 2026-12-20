import { apiRequest } from "./client";

type AccountPeriod = { account_id: number; start: string; end: string };
type Selection = AccountPeriod & { csv: string };
export type BenchmarkExport = Selection & { revision: string };
export type Comparison = {
  start: string;
  end: string;
  series: {
    identifier: string;
    source: string;
    version: string;
    payouts: "net" | "gross";
    costs: "after_costs" | "before_costs";
  };
  actual_kopecks: string | null;
  promo_adjustment_kopecks: string | null;
  adjusted_actual_kopecks: string | null;
  conditional_kopecks: string | null;
  actual_minus_conditional_kopecks: string | null;
  actual_xirr: string | null;
  conditional_xirr: string | null;
  reason_codes: string[];
  actual_xirr_reasons: string[];
  conditional_xirr_reasons: string[];
  blocked_date: string | null;
  short_period: boolean;
  observations: {
    event_date: string;
    level: string | null;
    investor_kopecks: string;
    role: "opening" | "closing" | "contribution" | "withdrawal";
  }[];
};
export function previewAccount(body: AccountPeriod, signal: AbortSignal) {
  return apiRequest<{
    reason_codes: string[];
    source?: { statement_from: string; statement_to: string; event_date: string };
  }>("/api/returns/benchmark/preview", {
    method: "POST",
    body,
    signal,
  });
}

export function compareAccount(body: Selection, signal: AbortSignal) {
  return apiRequest<{ comparison: Comparison; revision: string }>("/api/returns/benchmark", {
    method: "POST",
    body,
    signal,
  });
}

// Only the imported series survives a reload. Never attach a stored account id to another profile.
const key = "hermes.returns.total-return.v1";
export function savedSeries() {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}
export function storeSeries(csv: string) {
  if (csv) localStorage.setItem(key, csv);
  else localStorage.removeItem(key);
}
type Current = { label: string; selection: BenchmarkExport };
let current: Current | null = null;
export function selectComparison(next: Current | null) {
  current = next;
}
export function discardComparison(expected: Current) {
  if (current === expected) current = null;
}
export function selectedComparison() {
  return current && savedSeries() === current.selection.csv ? current : null;
}
