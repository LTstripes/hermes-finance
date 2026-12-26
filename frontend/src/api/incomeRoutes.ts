import { apiRequest } from "./client";
import { flowsPath } from "./flowReview";

export type Allocation = {
  follow_rule: boolean;
  purchase_key: string | null;
  purchased_kopecks: string;
  capitalized_kopecks: string;
  to_card_kopecks: string;
  spent_kopecks: string;
  available_kopecks: string;
};
export type Distribution = {
  received_kopecks: string;
  by_rule_kopecks: string;
  confirmed_operations_kopecks: string;
  purchase_within_rule_kopecks: string;
  confirmed_purchase_kopecks: string;
  purchase_outside_rule_kopecks: string;
  capitalized_kopecks: string;
  to_card_kopecks: string;
  spent_kopecks: string;
  available_kopecks: string;
  unknown_kopecks: string;
};
export type Payment = Distribution & {
  day: string | null;
  income_key: string;
  kind: "coupon" | "dividend" | "interest" | "other";
  account_name: string | null;
  instrument_name: string | null;
  payment_basis: string;
  rule_from: string | null;
  allocation_basis: string;
  allocation_id: number | null;
  stale_purchase_kopecks?: string | null;
  allocation: Allocation | null;
  purchases: {
    purchase_key: string;
    day: string;
    instrument_name: string;
    remaining_kopecks: string;
  }[];
};
export type IncomeRoutes = {
  month_id: number;
  period: string;
  payments: Payment[];
  totals: Distribution;
  balanced: boolean;
  accounts: { account_id: number; name: string; account_type: string; status: string }[];
  rules: { effective_from: string; account_ids: number[]; changed: boolean }[];
};
export const getIncomeRoutes = (monthId: number, signal: AbortSignal) =>
  apiRequest<IncomeRoutes>(`${flowsPath}/income-routes?month_id=${monthId}`, { signal });

export type SavingsAtDate = {
  as_of: string | null;
  records: {
    deposit_id?: number;
    account_id?: number;
    purpose: string;
    access: string;
    state?: string;
    balance_kopecks: string | number | null;
    obligation_kopecks?: string | number | null;
    free_after_obligation_kopecks: string | number | null;
  }[];
};
export const getSavingsAtDate = (monthId: number, signal: AbortSignal) =>
  apiRequest<SavingsAtDate>(`/api/owner-reference/savings/${monthId}`, { signal });
