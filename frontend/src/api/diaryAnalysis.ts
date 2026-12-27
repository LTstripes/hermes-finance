import { apiRequest } from "./client";
import type { ExpenseType } from "./spending";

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
export type ExportLabel = {
  ref: string;
  category: string;
  label: string;
  choice: string | null;
};
export type Mark = {
  category: string | null;
  expense_type: ExpenseType | null;
  payment_part: boolean | null;
  cadence: Cadence | null;
  mortgage: MortgageKind | null;
  event: string | null;
  group_name: string | null;
  refund_of: string | null;
};
export type DiaryLine = {
  ref: string;
  description: string;
  selectable: boolean;
  impact: string;
  date: string | null;
  amount: string;
  source: Source;
  category: string;
  base_category: string;
  expense_type: ExpenseType;
  source_type: ExpenseType;
  report_type: ExpenseType | null;
  usual: string | null;
  large: boolean;
  payment: {
    category: string;
    count: number;
    automatic: boolean;
    recurring: boolean;
    report: string;
    paid: string;
    difference: string;
  } | null;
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
  refund_candidates?: {
    ref: string;
    reason: "merchant" | "category_amount" | "category_date";
    available: string;
    after: string;
  }[];
};
type Dimension = { name: string; count: number; amount: string; refunds: string };
export type Life = {
  classified_count: number;
  unclassified_count: number;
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
    category: string;
    date: string | null;
    source: Source;
    description: string;
    group: string;
    amount: string;
    refunds: { ref: string; month: string; amount: string }[];
    net: string;
  }[];
};
export type DiaryCoverage = {
  total: Amount;
  covered: Amount;
  remaining: Amount;
  remaining_count: number;
  percent: Amount;
};
export type FullAnalysis = Analysis & {
  life: Life;
  editor: {
    revision: string;
    rows: DiaryLine[];
    coverage: DiaryCoverage;
    queue: string[];
    impact_queue: string[];
    safe_labels: string[];
    labels: ExportLabel[];
    mortgage_review: Array<
      Pick<DiaryLine, "ref" | "amount" | "source_type" | "report_type" | "expense_type"> & {
        month: string;
      }
    >;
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
export type LabelChange = { kind: "label"; ref: string; label: string | null };
export type ReviewCadence = Exclude<Cadence, "unknown">;
export type AnalysisChange =
  | AliasChange
  | LabelChange
  | { kind: "cadence"; refs: string[]; cadence: ReviewCadence }
  | { kind: "undo_cadence"; undo_id: string }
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
export function previewCadence(data: FullAnalysis, refs: string[], signal: AbortSignal) {
  return apiRequest<{
    amount: string;
    impact: string;
    after: DiaryCoverage;
    refunds: { month: string; ref: string; amount: string }[];
  }>(`/api/spending/analysis/${data.month}/preview`, {
    method: "POST",
    body: { kind: "cadence", revision: data.editor.revision, refs },
    signal,
  });
}
export function previewLabels(data: FullAnalysis, change: LabelChange) {
  return apiRequest<{ labels: ExportLabel[] }>(`/api/spending/analysis/${data.month}/preview`, {
    method: "POST",
    body: { revision: data.editor.revision, ...change },
  });
}
export function previewGroup(data: FullAnalysis, change: AliasChange) {
  return apiRequest<GroupPreview>(`/api/spending/analysis/${data.month}/preview`, {
    method: "POST",
    body: { revision: data.editor.revision, ...change },
  });
}
export function saveAnalysis(data: FullAnalysis, change: AnalysisChange) {
  return apiRequest<{ revision: string; undo_id?: string }>(
    `/api/spending/analysis/${data.month}`,
    {
      method: "PUT",
      body: { revision: data.editor.revision, ...change },
    },
  );
}
export function readAnalysis(month: string, previous: string | null, signal?: AbortSignal) {
  return apiRequest<FullAnalysis>(
    `/api/spending/analysis/${month}${previous ? `?previous=${previous}` : ""}`,
    { signal, cache: "no-store" },
  );
}
