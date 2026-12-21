import { apiRequest } from "./client";
import type { MoneyValue } from "./types";

export type SberCredit = {
  kind: "salary" | "advance" | "vacation" | "annual_bonus" | "bonus" | "travel_reimbursement";
  day: string;
  net_amount: MoneyValue;
};

export function listSberCredits(monthId: number, signal?: AbortSignal) {
  return apiRequest<SberCredit[] | null>(`/api/incomes/sber/${monthId}`, { method: "GET", signal });
}
