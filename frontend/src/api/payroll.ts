import { apiRequest } from "./client";
import type { Fact } from "./diaryAnalysis";
import type { SberCredit } from "./sberIncome";

export type Payroll = {
  reporting_month_id: number;
  gross: Fact;
  withheld: Fact;
  net: Fact;
  bank_salary: string | null;
  credits: { kind: SberCredit["kind"]; day: string; amount: string }[] | null;
  salary_net_basis: "unavailable" | "report_only" | "bank_total_matches" | "bank_differs";
  payroll_check:
    | "withheld_exceeds_gross"
    | "components_conflict"
    | "unverified"
    | "unavailable"
    | "aligned";
  estimated_tax: string | null;
  estimated_net: string | null;
  rates_bps: number[];
  year_basis: "history_gap" | "needs_review" | "salary_only";
};

export function getPayroll(monthId: number, signal: AbortSignal) {
  return apiRequest<Payroll>(`/api/incomes/payroll/${monthId}`, { method: "GET", signal });
}
