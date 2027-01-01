import { apiRequest } from "./client";
import type { MoneyValue } from "./types";

export type PayoutEventKind = "coupon" | "dividend" | "redemption";

export type MonthPayoutRow = {
  row_id: string;
  account_id: number;
  account_name: string;
  instrument_id: number;
  instrument_name: string;
  isin: string | null;
  kind: PayoutEventKind;
  expected_date: string | null;
  record_date: string | null;
  planned_quantity: string | null;
  eligible_quantity: string | null;
  planned: MoneyValue | null;
  expected: MoneyValue | null;
  actual: MoneyValue | null;
  net_received: MoneyValue | null;
  basis: "gross" | "net" | "announced";
  status: "matched" | "adjusted" | "credit_matched" | "waiting" | "unknown" | "review";
  explanation: string;
  action: string | null;
};

export type MonthPayoutReview = {
  month_id: number;
  snapshot_date: string;
  forecast_as_of: string | null;
  rows: MonthPayoutRow[];
  note: string | null;
};

export function getMonthPayoutReview(monthId: number, signal: AbortSignal) {
  return apiRequest<MonthPayoutReview>(`/api/months/${monthId}/payout-review`, {
    method: "GET",
    signal,
  });
}

export type PayoutPreviewStatus =
  | "new"
  | "unchanged"
  | "revised"
  | "possible_manual_duplicate"
  | "cancelled_by_provider"
  | "missing_from_provider"
  | "tentative"
  | "ambiguous_identity"
  | "unsupported"
  | "unavailable"
  | "error"
  | "position_gone";

export type PayoutCountingDecision = "keep_both" | "count_manual" | "count_provider";

export type PayoutContextRequest = {
  account_id: number;
  instrument_id: number;
  position_snapshot_id: number;
  forecast_version: string;
};

export type PayoutReconciliation = {
  reconciliation_id: number;
  expected_cash_flow_id: number;
  counting_decision: PayoutCountingDecision;
};

export type PayoutPreviewRow = {
  status: PayoutPreviewStatus;
  reporting_month_id: number;
  account_id: number;
  instrument_id: number;
  position_snapshot_id: number | null;
  quantity: string | null;
  provider: string;
  instrument_uid: string;
  event_kind: PayoutEventKind | null;
  identity_key: string | null;
  payment_date: string | null;
  per_unit_amount: string | null;
  currency: string | null;
  total_amount: MoneyValue | null;
  provider_status: string | null;
  source_method: string | null;
  applied_payout_id: number | null;
  applied_lifecycle: string | null;
  manual_candidate_ids: number[];
  reconciliation: PayoutReconciliation | null;
  selectable: boolean;
  default_selected: boolean;
  fingerprint: string | null;
  message: string | null;
};

export type PayoutPreview = {
  reporting_month_id: number;
  account_id: number;
  instrument_id: number;
  position_snapshot_id: number | null;
  quantity: string | null;
  provider: string;
  instrument_uid: string;
  rows: PayoutPreviewRow[];
};

export type PayoutBatchPreviewItem = {
  account_id: number;
  instrument_id: number;
  position_snapshot_id: number;
  provider: string | null;
  instrument_uid: string | null;
  status: "skipped" | "previewed" | "no_events" | "error" | string;
  message: string | null;
  preview: PayoutPreview | null;
};

export type PayoutBatchPreview = {
  reporting_month_id: number;
  forecast_version: string;
  summary: {
    total_positions: number;
    eligible_positions: number;
    with_events: number;
    without_events: number;
    errors: number;
    skipped: number;
  };
  items: PayoutBatchPreviewItem[];
};

export type PayoutRefreshStatus = {
  excluded_account_ids?: number[];
  reporting_month_id: number;
  positions_changed: number;
  forecast_as_of?: string | null;
  automatic_refresh?: {
    status: "idle" | "pending" | "running" | "completed" | "partial" | "needs_review" | "error";
    message: string;
    reason_codes: string[];
  } | null;
  items: Array<{
    account_id: number;
    instrument_id: number;
    position_snapshot_id: number;
    current_quantity: string;
    frozen_quantity: string;
    applied_payout_count: number;
  }>;
};

export type ManualDuplicateDecision = {
  expected_cash_flow_id: number;
  counting_decision: PayoutCountingDecision;
};

export type PayoutApplySelection = {
  provider: string;
  instrument_uid: string;
  event_kind: PayoutEventKind;
  identity_key: string;
  fingerprint: string;
  manual_duplicate_decision?: ManualDuplicateDecision | null;
};

export type PayoutApplyRequest = PayoutContextRequest & {
  rows: PayoutApplySelection[];
};

export type PayoutApplyItem = {
  payout_id: number;
  revision_id: number;
  revision_kind: string;
  provider: string;
  instrument_uid: string;
  event_kind: PayoutEventKind;
  identity_key: string;
  lifecycle: string;
  total_amount: MoneyValue;
  reconciliation_id: number | null;
  counting_decision: PayoutCountingDecision | null;
  expected_cash_flow_id: number | null;
};

export type PayoutApplyFailureCode =
  | "preview_changed"
  | "validation_error"
  | "provider_error"
  | "persistence_error"
  | "closed_month";

export type PayoutApplyResult = {
  success: boolean;
  selected_count: number;
  items: PayoutApplyItem[];
  error_code: PayoutApplyFailureCode | null;
  message: string | null;
};

export type DividendComparison = {
  purchase_basis_kopecks?: string | null;
  market_basis_kopecks?: string | null;
  bond_nkd_basis?: string | null;
  purchase_nkd_basis?: "included" | "unknown" | null;
  quantity: string | null;
  quantity_date: string | null;
  purchase_percent: string | null;
  market_percent: string | null;
  market_date: string | null;
};

export function bookedPayoutComparison(month: number, flow: number, signal: AbortSignal) {
  return apiRequest<DividendComparison>(
    `/api/months/${month}/investment-cash-flows/${flow}/comparison`,
    { signal },
  );
}

export type PayoutCalendarItem = {
  comparison_key?: string;
  expected_tax_amount?: MoneyValue | null;
  source_as_of_date?: string | null;
  dividend_comparison?: DividendComparison | null;
  payout_comparison?: DividendComparison | null;
  short_name?: string | null;
  source_kind: "manual" | "provider" | string;
  source_id: number;
  expected_date: string;
  flow_type: string;
  account_id: number;
  account_name: string;
  instrument_id: number;
  instrument_name: string | null;
  expected_net_amount: MoneyValue;
  is_confirmed: boolean | null;
  is_approximate: boolean;
  manual_source: string | null;
  provider: string | null;
  provider_instrument_uid: string | null;
  provider_identity_key: string | null;
  provider_lifecycle: string | null;
  reconciliation_id: number | null;
  counting_decision: PayoutCountingDecision | null;
  linked_manual_id: number | null;
  linked_provider_payout_id: number | null;
};

export type PayoutCalendarMonth = {
  actual_attribution_coverage?: "complete" | "unknown";
  year: number;
  month: number;
  coupon: MoneyValue;
  dividend: MoneyValue;
  interest: MoneyValue;
  redemption: MoneyValue;
  other: MoneyValue;
  passive_net: MoneyValue;
  total_net: MoneyValue;
  items: PayoutCalendarItem[];
};

export type DraftPayoutPosition = {
  short_name?: string | null;
  account_id: number;
  account_name: string;
  instrument_id: number;
  instrument_name: string;
  isin: string | null;
  position_snapshot_id: number;
  quantity: string;
  eligible: boolean;
  reason_codes: string[];
};

export type DraftPayoutContext = {
  reporting_month_id: number;
  snapshot_date: string;
  status: "draft" | "closed";
  context_digest: string;
  view_digest: string;
  eligible_positions: number;
  forecast_as_of?: string | null;
  items: DraftPayoutPosition[];
};

export type DraftPayoutResult = {
  reporting_month_id: number;
  readback_digest: string | null;
  summary: Record<"updated" | "unchanged" | "unsupported" | "needs_review" | "error", number>;
  items: (DraftPayoutPosition & { status: string; saved_payout_ids: number[] })[];
};

export async function getDraftPayoutContext(
  monthId: number,
  signal?: AbortSignal,
  current = false,
) {
  const value = await apiRequest<DraftPayoutContext>(
    `/api/months/${monthId}/${current ? "current-payouts" : "draft-payouts"}`,
    {
      signal,
    },
  );
  if (
    value.reporting_month_id !== monthId ||
    !Array.isArray(value.items) ||
    !/^[a-f0-9]{64}$/.test(value.view_digest)
  )
    throw new Error("Сохранённый финансовый DRAFT не подтверждён.");
  return value;
}

export async function refreshDraftPayouts(monthId: number, contextDigest: string, current = false) {
  const value = await apiRequest<DraftPayoutResult>(
    `/api/months/${monthId}/${current ? "current-payouts" : "draft-payouts"}/refresh`,
    {
      method: "POST",
      body: { context_digest: contextDigest, forecast_version: "v1" },
    },
  );
  if (value.reporting_month_id !== monthId || !Array.isArray(value.items))
    throw new Error("Результат обновления прогнозов не подтверждён.");
  return value;
}

export function previewPayouts(
  monthId: number,
  payload: PayoutContextRequest,
  signal?: AbortSignal,
): Promise<PayoutPreview> {
  return apiRequest<PayoutPreview>(`/api/months/${monthId}/payout-preview`, {
    method: "POST",
    body: payload,
    signal,
  });
}

export function previewPayoutsBatch(
  monthId: number,
  forecastVersion: string,
  positionSnapshotIds?: number[],
  signal?: AbortSignal,
): Promise<PayoutBatchPreview> {
  return apiRequest<PayoutBatchPreview>(`/api/months/${monthId}/payout-batch-preview`, {
    method: "POST",
    body: {
      forecast_version: forecastVersion,
      ...(positionSnapshotIds ? { position_snapshot_ids: positionSnapshotIds } : {}),
    },
    signal,
  });
}

export function getPayoutRefreshStatus(
  monthId: number,
  signal?: AbortSignal,
): Promise<PayoutRefreshStatus> {
  return apiRequest<PayoutRefreshStatus>(`/api/months/${monthId}/payout-refresh-status`, {
    method: "GET",
    signal,
  });
}

export function applyPayouts(
  monthId: number,
  payload: PayoutApplyRequest,
  signal?: AbortSignal,
): Promise<PayoutApplyResult> {
  return apiRequest<PayoutApplyResult>(`/api/months/${monthId}/payout-apply`, {
    method: "POST",
    body: payload,
    signal,
  });
}

export type PayoutCalendarScope = {
  monthId: number;
  forecastVersion: string;
  current: boolean;
  fromDate?: string;
};

function calendarQuery({ monthId, forecastVersion, current, fromDate }: PayoutCalendarScope) {
  const query = new URLSearchParams({
    month_id: String(monthId),
    forecast_version: forecastVersion,
  });
  if (current) query.set("current", "true");
  if (fromDate) query.set("from_date", fromDate);
  return query;
}

export function getCalendarComparison(
  scope: PayoutCalendarScope,
  comparisonKey: string,
  signal: AbortSignal,
) {
  const query = calendarQuery(scope);
  query.set("comparison_key", comparisonKey);
  return apiRequest<{ comparison_key: string; comparison: DividendComparison }>(
    `/api/payouts/calendar/comparison?${query}`,
    { signal },
  );
}

export function listPayoutCalendar(
  monthId: number,
  forecastVersion: string,
  signal?: AbortSignal,
  current = false,
  fromDate?: string,
  comparisons: "inline" | "deferred" = "inline",
): Promise<PayoutCalendarMonth[]> {
  const query = calendarQuery({ monthId, forecastVersion, current, fromDate });
  if (comparisons === "deferred") query.set("include_comparisons", "false");
  return apiRequest<PayoutCalendarMonth[]>(`/api/payouts/calendar?${query.toString()}`, {
    method: "GET",
    signal,
  });
}
