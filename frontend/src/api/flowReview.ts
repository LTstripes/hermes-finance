import { apiRequest } from "./client";

export type BankLeg = {
  bank_id: number;
  day: string;
  operation_day: string | null;
  bank: string;
  purpose: string;
  amount_kopecks: string;
  eligible: boolean;
  reason: string | null;
  direction: string;
};
export type Crossing = {
  flow_id?: string;
  ledger_id?: number;
  day: string;
  account_id: number;
  amount_kopecks: string;
  direction: string;
  scope: string;
  source: string;
  purpose?: string;
  candidates?: BankLeg[];
  bank_id?: number | null;
  decision_id?: number | null;
  can_revoke?: boolean;
  material?: string;
  documents?: number[];
  currency?: string;
};
export type Participation = {
  account_id: number;
  name: string;
  account_type: string;
  status: string;
  gap: boolean;
  included: boolean | null;
  changed: boolean;
  periods: { start: string; end: string | null; included: boolean }[];
};
export type FundingRow = {
  account_id: number;
  statement_top_ups_kopecks: string | null;
  contributions_kopecks: string | null;
  withdrawals_kopecks: string | null;
  portfolio_contributions_kopecks: string | null;
  portfolio_withdrawals_kopecks: string | null;
  cash: string;
  cash_source: string | null;
  in_kind: string;
  portfolio_cash: string;
  document: string;
  events: Crossing[];
  details: {
    day: string;
    document: number;
    ordinal: number;
    purpose: string;
    amount_kopecks: string;
    confirmed: boolean;
    currency: string;
  }[];
};
export type FundingMonth = {
  month_id: number;
  period: string;
  closed: boolean;
  pending: number;
  incomplete: number;
  accounts: FundingRow[];
  unmatched_bank: BankLeg[];
};
export type FlowGroup = {
  day: string;
  account_ids: number[];
  flow_ids: number[];
  historical: boolean;
  binding: string | null;
  pre: boolean;
  post: boolean;
  ready: boolean;
  closed: boolean;
};
export type FlowReview = {
  start: string;
  end: string;
  account_id: number | null;
  accounts: Participation[];
  months: FundingMonth[];
  groups: FlowGroup[];
  positions: {
    day: string;
    account_id: number;
    instrument_id: number;
    name: string;
    price_day: string | null;
    reason: string;
  }[];
  longest: { start: string; end: string; twrr_percentage_points: string } | null;
};
export type FlowPreview = {
  confirmation_digest: string;
  blockers: string[];
  count?: number;
  lines?: {
    day: string;
    account_id: number;
    direction: string;
    amount_kopecks: string;
    role: string;
    flow_id: string;
    bank: BankLeg | null;
  }[];
};
export const flowsPath = "/api/performance/flows";
export function getFlowReview(
  start: string,
  end: string,
  accountId: number | null,
  signal: AbortSignal,
) {
  const params = new URLSearchParams({ start, end });
  if (accountId !== null) params.set("account_id", String(accountId));
  return apiRequest<FlowReview>(`${flowsPath}?${params.toString()}`, { signal });
}
