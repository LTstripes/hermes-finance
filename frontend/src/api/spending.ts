import { apiDownload, apiMultipart, apiRequest } from "./client";
import type { MoneyValue } from "./types";

export type ExpenseType = "mandatory" | "comfortable" | "other";
export type SpendingSource =
  | "alfa"
  | "cash"
  | "sber_pdf"
  | "sber"
  | "manual_other"
  | "month_entries";
export type Coverage = { from: string | null; to: string | null; full: boolean };
export type StatementCoverage = Coverage & {
  closing_unverified?: boolean;
  source: "sber_pdf" | "alfa_csv";
  label: string;
  periods: Pick<Coverage, "from" | "to">[];
};
type SpendingSources = {
  statement_coverage?: StatementCoverage[];
  has_manual: boolean;
  statement_account_count: number;
  included_sources: ("alfa_csv" | "sber_pdf" | "manual_md" | "expense_entries")[];
};
export type SpendingComparison = {
  average_total: MoneyValue;
  delta_percent: string | null;
  unsettled: boolean;
  category_changes: { id: number; name: string; delta: MoneyValue }[] | null;
  months: (SpendingSources & { month: string; same_accounts: boolean })[];
};
export type SpendingHistoryItem = SpendingSources & {
  month: string;
  loaded: boolean;
  total: MoneyValue | null;
  by_type: Record<ExpenseType, MoneyValue | null>;
  by_category?:
    | {
        id: number;
        name: string;
        amount: MoneyValue;
        by_source: Partial<Record<SpendingSource, MoneyValue>>;
      }[]
    | null;
  refunds_total: MoneyValue | null;
  coverage: Coverage;
  partial: boolean;
  has_statement: boolean;
  month_entries_total: MoneyValue;
};
type History = { items: SpendingHistoryItem[]; has_more: boolean };
export type SpendingCategory = { id: number; name: string; expense_type: ExpenseType };
export type CategoryAmount = {
  id: number;
  name: string;
  type: ExpenseType;
  mixed_types?: boolean;
  amount: MoneyValue;
  share_percent: string | null;
  average_3m: MoneyValue | null;
  delta_percent: string | null;
  is_new: boolean;
};
export type SpendingOperation = {
  id: number;
  date: string | null;
  description: string;
  category_id: number | null;
  category_name: string;
  source: SpendingSource;
  amount: MoneyValue;
  kind: "refund" | "purchase";
  processing: boolean;
  linked_entry: {
    category: string;
    amount: MoneyValue;
    payments?: MoneyValue;
    difference?: MoneyValue;
    parts?: number;
    automatic?: boolean;
  } | null;
  is_month_entry: boolean;
};
type OperationList = {
  items: SpendingOperation[];
  total_count: number;
  filtered_total: MoneyValue;
};
export type EntryLink = {
  id: number | null;
  expense_entry_id: number;
  entry_category: string;
  month_amount: MoneyValue;
  diary_amount: MoneyValue;
  automatic: boolean;
  confirmed: boolean;
  operation_ids: number[];
};
type Day = { day: number; cumulative: MoneyValue };
export type SpendingMonth = SpendingHistoryItem & {
  known_subtotal: MoneyValue;
  processing_count: number;
  accepted_pending_count?: number;
  reviewable_pending_count?: number;
  processing_total: MoneyValue;
  by_source: Partial<Record<SpendingSource, MoneyValue>>;
  categories: CategoryAmount[];
  categories_by_type: Record<ExpenseType, CategoryAmount[]>;
  positive_categories: CategoryAmount[];
  comparison: (SpendingComparison & { same_accounts: SpendingComparison | null }) | null;
  cash: { withdrawn: MoneyValue | null; recorded: MoneyValue };
  entry_links: EntryLink[];
  open_exceptions: { count: number; excluded_count: number; double_risk_count: number };
  top_purchases: SpendingOperation[];
  daily: {
    current: Day[];
    previous: { month: string; points: Day[] } | null;
    previous_unavailable_reason: "not_loaded" | "partial" | null;
    undated_total: MoneyValue;
    month_entries_total: MoneyValue;
  };
};
export type SpendingRule = {
  id: number;
  scope: "merchant" | "bank_category";
  key: string;
  action: "expense" | "refund" | "not_spending";
  category_id: number | null;
};
export type FileKind = "statement" | "manual";
export type StatementInspection = {
  month: string | null;
  row_count: number;
  problem: "invalid_file" | "empty" | "multiple_months" | "period_mismatch" | "too_large" | null;
};
export type FileProblem = {
  file: FileKind;
  code: string;
  line?: number;
  page?: number;
  operation?: number;
  file_month?: string | null;
  from?: string;
  to?: string;
};
export type PreviewRow = {
  source?: "alfa_csv" | "sber_pdf" | "manual_md";
  id: number;
  operation_date: string | null;
  description: string;
  category?: string | null;
  bank_category?: string | null;
  amount_kopecks: number;
  currency: string;
  kind?: string;
  status?: string;
  pending_decision?: "accept" | "exclude" | null;
  fingerprint: string;
  ordinal: number;
};
export type ExceptionGroup =
  | "transfer"
  | "possible_duplicate"
  | "refund"
  | "entry_link"
  | "foreign_currency"
  | "unknown_debit"
  | "new_category"
  | "uncategorized";
export type RowAction = "expense" | "refund" | "not_spending" | "separate" | "duplicate";
type PreviousDecision = { action?: RowAction; decision?: RowAction; description?: string };
export type SpendingException = {
  status?: string;
  source?: PreviewRow["source"];
  transfer_candidates?: PreviewRow[];
  suggested_entry?: { category: string; amount: MoneyValue } | null;
  saved_only?: boolean;
  id: string;
  expense_entry_id?: number;
  review_id?: number;
  link_id?: number;
  fingerprint?: string;
  ordinal?: number;
  group: ExceptionGroup;
  date?: string | null;
  description?: string;
  amount?: MoneyValue;
  bank_category?: string | null;
  category?: string;
  candidates: PreviewRow[];
  remember_key: string | null;
  remember_default: boolean;
  carried_over_failed: boolean;
  previous_decision?: PreviousDecision | null;
  previous_decisions?: PreviousDecision[];
  counted_now: boolean;
  kind_hint: string | null;
  recurring: boolean;
};
export type Resolution = {
  id: string;
  action: RowAction | "link" | "unlink" | "acknowledge";
  category?: string;
  duplicate_of_id?: number;
  operation_ids?: number[];
  remember?: boolean;
};
export type PendingDecision = Pick<PreviewRow, "fingerprint" | "ordinal"> & {
  action: "accept" | "exclude" | "defer";
};
export type PreviewDecision = {
  pending?: PendingDecision[];
  revision?: string;
  choices?: (Omit<Resolution, "id" | "action" | "operation_ids"> & {
    action: RowAction;
    fingerprint: string;
    ordinal: number;
  })[];
  entry_links?: {
    expense_entry_id: number;
    action: "link" | "separate";
    operation_ids?: number[];
    remember?: boolean;
  }[];
  skip_error_lines?: number[];
};
export type SpendingPreview = {
  revision?: string;
  pending_items?: PreviewRow[];
  delta?: MoneyValue | null;
  preview_id: string;
  month: string;
  stale: boolean;
  applicable: boolean;
  total_before: MoneyValue | null;
  total_after: MoneyValue | null;
  statement_coverage?: StatementCoverage[];
  sets: {
    source?: PreviewRow["source"];
    control?: Record<"opening" | "credits" | "debits" | "closing", MoneyValue>;
    closing_mismatch?: {
      bank: MoneyValue;
      ledger: MoneyValue;
      difference: MoneyValue;
      page: number;
      operation: number;
    };
    income_by_kind?: Record<string, MoneyValue>;
    label: string;
    kind: FileKind;
    added: number;
    changed: number;
    removed: number;
    total_before: MoneyValue | null;
    total_after: MoneyValue;
    removed_items: PreviewRow[];
    added_items?: PreviewRow[];
    changed_items: (PreviewRow & { previous?: PreviewRow })[];
  }[];
  exceptions: SpendingException[];
  operations: PreviewRow[];
  technical: { count: number; items: PreviewRow[] };
  processing: { count: number; amount: MoneyValue };
  coverage: Coverage;
  out_of_month: { count: number; from: string | null; to: string | null };
  file_errors: FileProblem[];
  blocking: {
    needs_removal_confirmation: boolean;
    needs_partial_confirmation?: boolean;
    unreadable_manual_rows: number[];
  };
  entry_links: EntryLink[];
  added: number;
  changed: number;
  removed: number;
};
type Exceptions = {
  pending_items?: PreviewRow[];
  pending_token?: string;
  month: string;
  items: SpendingException[];
  count: number;
  total: MoneyValue | null;
};
type ApplyResult = Pick<SpendingPreview, "added" | "changed" | "removed"> & {
  month: SpendingMonth;
};

const root = "/api/spending";
function query(params: Record<string, string | number | undefined>) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) search.set(key, String(value));
  }
  return search.size ? `?${search}` : "";
}

export const spendingApi = {
  history: (
    until?: string,
    count = 12,
    category?: number,
    signal?: AbortSignal,
    expenseType?: ExpenseType,
  ) =>
    apiRequest<History>(
      `${root}${category === undefined ? "/months" : `/categories/${category}/history`}${query({ until, count, expense_type: expenseType })}`,
      { signal },
    ),
  month: (month: string, signal?: AbortSignal) =>
    apiRequest<SpendingMonth>(`${root}/months/${month}`, { signal, cache: "no-store" }),
  operations: (
    month: string,
    category?: number,
    source?: SpendingSource,
    limit?: number,
    signal?: AbortSignal,
    expenseType?: ExpenseType,
  ) =>
    apiRequest<OperationList>(
      `${root}/operations${query({ month, category, source, limit, expense_type: expenseType })}`,
      {
        signal,
      },
    ),
  template: (month: string) => apiDownload(`${root}/manual-template${query({ month })}`),
  inspectStatement: (file: File, signal: AbortSignal) => {
    const form = new FormData();
    form.set("statement", file);
    return apiMultipart<StatementInspection>(`${root}/history/inspect`, form, signal);
  },
  preview: (month: string, files: Partial<Record<FileKind, File>>) => {
    const form = new FormData();
    form.set("month", month);
    for (const kind of ["statement", "manual"] as const) {
      const file = files[kind];
      if (file) form.set(kind, file);
    }
    return apiMultipart<SpendingPreview>(`${root}/preview`, form);
  },
  decide: (id: string, body: PreviewDecision) =>
    apiRequest<SpendingPreview>(`${root}/preview/${id}/decisions`, { method: "POST", body }),
  appliedResult: (id: string) =>
    apiRequest<ApplyResult>(`${root}/preview/${id}/result`, { method: "GET", cache: "no-store" }),
  apply: (
    id: string,
    confirm_removal: boolean,
    skip_unreadable_manual: boolean,
    confirm_partial = false,
    revision?: string,
  ) =>
    apiRequest<ApplyResult>(`${root}/preview/${id}/apply`, {
      method: "POST",
      body: {
        confirm_removal,
        skip_unreadable_manual,
        ...(confirm_partial ? { confirm_partial } : {}),
        revision,
      },
    }),
  exceptions: (month: string, signal?: AbortSignal) =>
    apiRequest<Exceptions>(`${root}/exceptions${query({ month })}`, { signal, cache: "no-store" }),
  savePending: (month: string, token: string, pending: PendingDecision[]) =>
    apiRequest<Exceptions>(`${root}/exceptions/pending${query({ month })}`, {
      method: "POST",
      body: { token, pending },
    }),
  resolve: (month: string, decision: Resolution) =>
    apiRequest<{ exceptions: Exceptions; month: SpendingMonth }>(
      `${root}/exceptions/decisions${query({ month })}`,
      { method: "POST", body: { decisions: [decision] } },
    ),
  categories: (signal?: AbortSignal) =>
    apiRequest<SpendingCategory[]>(`${root}/categories`, { signal, cache: "no-store" }),
  patchCategory: (id: number, body: Partial<Pick<SpendingCategory, "name" | "expense_type">>) =>
    apiRequest<SpendingCategory>(`${root}/categories/${id}`, { method: "PATCH", body }),
  mergeCategory: (id: number, target_id: number) =>
    apiRequest<SpendingCategory>(`${root}/categories/${id}/merge`, {
      method: "POST",
      body: { target_id },
    }),
  rules: (signal?: AbortSignal) =>
    apiRequest<SpendingRule[]>(`${root}/rules`, { signal, cache: "no-store" }),
  deleteRule: (id: number) => apiRequest(`${root}/rules/${id}`, { method: "DELETE" }),
  links: (signal?: AbortSignal) =>
    apiRequest<(EntryLink & { month: string })[]>(`${root}/entry-links`, {
      signal,
      cache: "no-store",
    }),
  unlink: (id: number) => apiRequest(`${root}/entry-links/${id}`, { method: "DELETE" }),
};
