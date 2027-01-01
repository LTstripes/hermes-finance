import { apiRequest } from "./client";
import type { StatementCoverage } from "./spending";
import type { PositionSnapshot } from "./types";

export type ExpenseBasis = "manual" | "diary";
export type CapitalReconciliation = {
  needs_review?: boolean;
  start_date: string;
  end_date: string;
  start_kopecks: number;
  end_kopecks: number;
  change_kopecks: number;
  report_residual_kopecks: number;
  diary_residual_kopecks: number | null;
  partial: boolean;
  classes: Partial<Record<"cash" | "deposits" | "positions" | "gold" | "debts", number>>;
  steps: {
    code: "flow" | "market" | "valuation" | "gold";
    report_kopecks: number;
    diary_kopecks: number | null;
    report_residual_kopecks: number;
    diary_residual_kopecks: number | null;
    partial: boolean;
  }[];
  accounts: {
    row_key: string;
    name: string;
    start_kopecks: number | null;
    end_kopecks: number | null;
    delta_kopecks: number | null;
    market_kopecks: number | null;
    valuation_kopecks: number | null;
    price_dates: string[];
    price_carries?: {
      instrument: string | null;
      snapshot_date: string | null;
      price_date: string;
      reason: NonNullable<PositionSnapshot["price_carry_reason"]>;
    }[];
    hint: string | null;
  }[];
};
export type CloseExpenses = {
  reporting_month_id: number;
  month: string;
  lifecycle: "draft" | "closed";
  token: string;
  basis: ExpenseBasis;
  status: "available" | "missing" | "needs_review" | "pending";
  partial: boolean;
  changed: boolean;
  report_partial: boolean | null;
  report_kopecks: number;
  report_sources: Record<string, number>;
  manual_kopecks: number;
  template_kopecks: number;
  diary_kopecks: number | null;
  known_subtotal_kopecks: number;
  linked_report_kopecks: number;
  linked_payments_kopecks: number;
  unlinked_bank_kopecks: number;
  unlinked_manual_kopecks: number;
  rounding_delta_kopecks: number;
  expense_delta_kopecks: number | null;
  income_kopecks: number;
  savings_kopecks: number;
  balance_kopecks: number;
  diary_balance_kopecks: number | null;
  manual_balance_kopecks: number;
  coverage_kind: string;
  statement_account_count: number;
  statement_coverage?: StatementCoverage[];
  returns_kopecks: number;
  pending_count: number;
  accepted_pending_count?: number;
  pending_kopecks: number;
  linked_count: number;
  excluded_count: number;
  duplicate_count: number;
  exception_count: number;
  capital?: CapitalReconciliation | null;
};

const path = (id: number) => `/api/spending/close/${id}`;
export const closeExpenses = {
  read: (id: number, signal?: AbortSignal) => apiRequest<CloseExpenses>(path(id), { signal }),
  choose: (id: number, basis: ExpenseBasis, token: string) =>
    apiRequest<Pick<CloseExpenses, "reporting_month_id" | "basis" | "report_kopecks">>(path(id), {
      method: "POST",
      body: { basis, token },
    }),
};
