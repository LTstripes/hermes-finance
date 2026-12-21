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
  ordinary_with_estimate: Amount;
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
type Source = "alfa_csv" | "sber_pdf" | "manual_md" | "expense_entries";
type Cadence = "regular" | "subscription" | "one_off" | "unknown";
type MortgageKind = "payment" | "principal" | "interest" | "early" | "other";
export type Mark = {
  cadence: Cadence | null;
  mortgage: MortgageKind | null;
  event: string | null;
  group_name: string | null;
  refund_of: string | null;
};
export type DiaryLine = {
  ref: string;
  date: string | null;
  amount: string;
  source: Source;
  category: string;
  original: string;
  alias_group: string | null;
  group: string;
  event: string | null;
  cadence: Cadence;
  mortgage: MortgageKind | null;
  pending: boolean;
  reason:
    | "owner"
    | "schedule"
    | "report"
    | "mortgage"
    | "refund"
    | "lost_link"
    | "refund_excess"
    | "refund_date"
    | "refund_unverified"
    | "unclassified";
  bucket: "ordinary" | "events" | "one_off" | "unknown";
  edit: Mark;
  recurring_hint: boolean;
  suggestions: string[];
};
type Dimension = { name: string; count: number; amount: string; refunds: string };
export type Life = {
  known: Amount;
  ordinary: Amount;
  events: Amount;
  one_off: Amount;
  unknown: Amount;
  subscriptions: Amount;
  ordinary_comparable: boolean;
  previous_ordinary: Amount;
  groups: Dimension[];
  event_totals: Dimension[];
  threshold: string;
  large: {
    ref: string;
    date: string | null;
    source: Source;
    description: string;
    group: string;
    amount: string;
    refunds: { ref: string; month: string; amount: string }[];
    net: string;
  }[];
};
export type FullAnalysis = Analysis & {
  life: Life;
  editor: {
    revision: string;
    rows: DiaryLine[];
    events: string[];
    groups: string[];
    purchases: {
      ref: string;
      date: string | null;
      group: string;
      category: string;
      amount: string;
    }[];
  };
};
export type AliasChange = { kind: "alias"; ref: string; group_name: string | null };
export type AnalysisChange =
  | AliasChange
  | { kind: "threshold"; amount: string }
  | ({ kind: "mark"; ref: string } & Mark);
export type GroupPreview = {
  count: number;
  months: number;
  refs: string[];
  amount: string;
  target: string;
  before: string;
  after: string;
};
export function previewGroup(data: FullAnalysis, change: AliasChange) {
  return apiRequest<GroupPreview>(`/api/spending/analysis/${data.month}/preview`, {
    method: "POST",
    body: { revision: data.editor.revision, ...change },
  });
}
export function saveAnalysis(data: FullAnalysis, change: AnalysisChange) {
  return apiRequest<{ revision: string }>(`/api/spending/analysis/${data.month}`, {
    method: "PUT",
    body: { revision: data.editor.revision, ...change },
  });
}
export function readAnalysis(month: string, previous: string | null, signal?: AbortSignal) {
  return apiRequest<FullAnalysis>(
    `/api/spending/analysis/${month}${previous ? `?previous=${previous}` : ""}`,
    { signal, cache: "no-store" },
  );
}
