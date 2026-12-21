import { apiRequest } from "./client";

type Period = { from: string; to: string };
export type Amount = string | null;
export type Fact = {
  amount: Amount;
  state: "missing" | "zero" | "recorded" | "partial" | "ambiguous_zero";
  source: string;
};
export type Evidence = {
  report: Fact;
  savings: Fact;
  diary_minus_report: Amount;
  active: Fact;
  gross: Fact;
  withheld: Fact;
  net: Fact;
  dated: Fact;
  received_dates: string[];
  bank_salary: Fact;
  taxable_ytd: Amount;
  estimated_tax: Fact;
  estimated_net: Fact;
  checks: string[];
};
export type Mortgage = {
  status: "paid" | "manual" | "missing" | "review";
  contract: Amount;
  bank: Amount;
  manual: Amount;
  replaced_report: Amount;
  payment: Amount;
  principal: Amount;
  interest: Amount;
  early_principal: Amount;
  estimate: Amount;
  with_estimate: Amount;
  balance: Amount;
  balance_source: "confirmed" | "carried" | "legacy" | "multiple" | "missing";
  balance_date: string | null;
  snapshot_date: string | null;
  balance_change: Amount;
};
export type Analysis = {
  mortgage: Mortgage | null;
  month: string;
  months: string[];
  diary: Fact;
  limits: string[];
  accounts: {
    ref: string;
    bank: "sber_pdf" | "alfa_csv";
    full: boolean;
    periods: Period[];
    gaps: Period[] | null;
    amount: string;
  }[];
  manual_file: boolean;
  additions: {
    method: "cash" | "alfa" | "sber" | "other" | "report";
    count: number;
    amount: string;
  }[];
  financial: Evidence;
  comparison: {
    previous: string | null;
    comparable: boolean;
    limits: string[];
    common_accounts: string[];
    current_bank: Amount;
    previous_bank: Amount;
    previous_total: Amount;
  };
};
export function readAnalysis(month: string, previous: string | null, signal: AbortSignal) {
  return apiRequest<Analysis>(
    `/api/spending/analysis/${month}${previous ? `?previous=${previous}` : ""}`,
    { signal, cache: "no-store" },
  );
}
