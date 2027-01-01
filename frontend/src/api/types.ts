/** Shared API types matching backend contracts. */

/** Accepted #535 read-only class-return projection; decimal percentage points. */
export type PerformanceAssetClass = "stock" | "bond" | "gold" | "deposit";

export type ClassReturnMetric = {
  availability: "available" | "not_computable";
  quality: "exact" | "unavailable";
  value: string | null;
  value_unit: "percentage_points";
  reason_codes: string[];
  reason_source: "evidence" | "solver" | null;
};

export type ClassReturns = {
  asset_class: string;
  requested_period: { start_date: string; end_date: string };
  actual_covered_period: { start_date: string | null; end_date: string | null };
  performance_currency: string;
  valuation_basis: "persisted_rub_market_value_kopecks";
  historical_account_ids: number[];
  coverage_state: string;
  coverage_provenance: Array<{
    id: number;
    revision: number;
    asset_class: "stock" | "bond" | "gold";
    covered_from: string;
    covered_to: string;
    coverage_state: "complete" | "unknown" | "revoked";
    provenance_kind: "owner_attestation";
    provenance_reference: string | null;
    opening_inventory_complete: boolean;
    closing_inventory_complete: boolean;
  }>;
  eligibility_status: "eligible" | "unavailable" | "unsupported";
  evidence_reason_codes: string[];
  xirr: ClassReturnMetric & { annualized: true };
  twrr: ClassReturnMetric & { annualized: false };
};

export type ApiErrorDetail = {
  field: string;
  message: string;
};

export type ApiErrorBody = {
  code: string;
  message: string;
  details: ApiErrorDetail[];
};

export type ApiErrorResponse = {
  error: ApiErrorBody;
};

export type MoneyValue = {
  amount: string;
  currency: string;
};

export type ReportingMonthStatus = "draft" | "closed";

export type ReportingMonthSource = "manual" | "excel_migration" | "alfa_pdf" | string;

export type ReportingMonth = {
  expense_basis?: "diary";
  id: number;
  year: number;
  month: number;
  status: ReportingMonthStatus;
  snapshot_date: string;
  source: ReportingMonthSource;
};

export type MonthWorkingStatus = {
  month: ReportingMonth | null;
  completed_steps: number;
  total_steps: number;
};

export type ReportingMonthCreate = {
  year: number;
  month: number;
  snapshot_date: string;
  source?: ReportingMonthSource;
};

export type ReportingMonthClone = {
  year: number;
  month: number;
  snapshot_date: string;
};

export type ReportingMonthUpdate = {
  snapshot_date?: string;
  source?: ReportingMonthSource;
};

export type CloseReadinessSeverity = "hard_blocker" | "warning" | "info";

export type CloseReadinessItem = {
  severity: CloseReadinessSeverity;
  code: string;
  message: string;
  context: Record<string, unknown>;
};

export type CloseReadiness = {
  year: number;
  month: number;
  status: ReportingMonthStatus;
  snapshot_date: string | null;
  source: ReportingMonthSource;
  can_close: boolean;
  items: CloseReadinessItem[];
  intentional_empty_close?: IntentionalEmptyCloseOption | null;
};

export type EmptyCloseIdentity = {
  month_id: number;
  year: number;
  month: number;
  snapshot_date: string;
  expected_identity: string;
};

export type IntentionalEmptyCloseOption = EmptyCloseIdentity & {
  command: "close_intentionally_empty_manual_month";
  policy_version: "intentional_empty_manual_month_v1";
  eligible: boolean;
};

export type IntentionalEmptyCloseCommand = EmptyCloseIdentity & {
  command: "close_intentionally_empty_manual_month";
  policy_version: "intentional_empty_manual_month_v1";
  request_id: string;
  reason: string;
};

// Historical command outcome; this receipt never asserts the current status
// after Reopen. Consumers must GET the month/readiness again.
export type IntentionalEmptyCloseReceipt = EmptyCloseIdentity & {
  request_id: string;
  policy_version: "intentional_empty_manual_month_v1";
  reason: string;
  closed_at: string;
  result_status: "closed";
};

export type BackupSource = {
  name: string;
  size_bytes: number;
};

export type BackupMetadata = {
  id: string;
  name: string;
  created_at: string;
  size_bytes: number;
  source_database: BackupSource;
};

export type RestoreResponse = {
  restored_backup: BackupMetadata;
  pre_restore_backup: BackupMetadata;
};

export type HealthResponse = {
  status: "ok";
  version: string;
};

export type PortfolioXirr = {
  metric: "xirr";
  scope: "portfolio";
  performance_currency: string;
  value: string | null;
  value_unit: "percentage_points";
  annualized: true;
  period: {
    start_date: string;
    end_date: string;
  };
  availability: "available" | "not_computable";
  quality: "exact" | "unavailable";
  reason_codes: string[];
};

export type PortfolioTwrr = {
  metric: "twrr";
  scope: "portfolio" | "account";
  account_id: number | null;
  performance_currency: string;
  value: string | null;
  value_unit: "percentage_points";
  annualized: false;
  period: {
    start_date: string;
    end_date: string;
  };
  availability: "available" | "not_computable";
  quality: "exact" | "unavailable";
  reason_codes: string[];
};

/** Read-only readiness projection (accepted #530): coherent availability + final results. */

export type PerformanceReadinessScope = "portfolio" | "account";

export type PerformanceReadinessMetric = {
  metric: "xirr" | "twrr";
  scope: PerformanceReadinessScope;
  account_id: number | null;
  performance_currency: string;
  value: string | null;
  value_unit: "percentage_points";
  annualized: boolean;
  period: {
    start_date: string;
    end_date: string;
  };
  availability: "available" | "not_computable";
  quality: "exact" | "unavailable";
  reason_codes: string[];
};

export type PerformanceReadinessRefs = {
  account_ids: number[];
  reporting_month_ids: number[];
  external_flow_ids: number[];
  legacy_flow_ids: number[];
  movement_ids: number[];
  boundary_group_ids: number[];
  dates: string[];
};

export type PerformanceReadinessCapability =
  | "available"
  | "requires_reopen"
  | "not_implemented"
  | "source_required"
  | "unsupported";

export type PerformanceReadinessActionKind =
  | "select_interval"
  | "review_month"
  | "review_scope"
  | "review_cash_binding"
  | "review_cash_history"
  | "review_legacy_flows"
  | "review_external_flows"
  | "review_transfer"
  | "review_in_kind_history"
  | "review_in_kind_movement"
  | "review_observations"
  | "review_fx"
  | "inspect_result";

export type PerformanceReadinessAction = {
  kind: PerformanceReadinessActionKind;
  capability: PerformanceReadinessCapability;
  params: PerformanceReadinessRefs;
  verify: "reread_readiness";
};

export type PerformanceReadinessDiagnostic = {
  key: string;
  reason_codes: string[];
  affected_metrics: Array<"xirr" | "twrr">;
  category: "actionable" | "limitation";
  refs: PerformanceReadinessRefs;
  action: PerformanceReadinessAction;
};

/** Minimal evidence surface used by the leaf Performance UI. Extra backend fields are ignored. */
export type PerformanceReadinessEvidence = {
  scope: PerformanceReadinessScope;
  account_id: number | null;
  start_date: string;
  end_date: string;
  performance_currency: string;
  availability: "available" | "not_computable";
  reason_codes: string[];
  scope_membership: {
    status: string;
    account_ids: number[];
    missing_or_ambiguous_account_ids: number[];
    reason_codes: string[];
  };
  cash_boundary_coverage: {
    status: string;
    account_ids: number[];
    missing_or_incomplete_account_ids: number[];
    reason_codes: string[];
  };
  in_kind_boundary_coverage: {
    status: string;
    account_ids: number[];
    missing_or_incomplete_account_ids: number[];
    reason_codes: string[];
  };
};

export type PerformanceReadiness = {
  schema_version: 1;
  scope: PerformanceReadinessScope;
  account_id: number | null;
  start_date: string;
  end_date: string;
  performance_currency: string;
  xirr: PerformanceReadinessMetric;
  twrr: PerformanceReadinessMetric;
  evidence: PerformanceReadinessEvidence;
  diagnostics: PerformanceReadinessDiagnostic[];
};

export type PerformanceAttributionEvidence = {
  opening_valuation: {
    availability: "available" | "not_computable";
    reason_codes: string[];
  };
  closing_valuation: {
    availability: "available" | "not_computable";
    reason_codes: string[];
  };
  scope_membership: {
    status: "complete" | "unavailable" | "unknown";
    reason_codes: string[];
  };
  cash_boundary_coverage: {
    status: "complete" | "unavailable" | "unknown";
    reason_codes: string[];
  };
  in_kind_boundary_coverage: {
    status: "complete" | "unavailable" | "unknown";
    reason_codes: string[];
  };
  external_flows: {
    status: "complete" | "unavailable" | "unknown";
    reason_codes: string[];
  };
};

export type PerformanceAttribution = {
  contract: "PERF04A";
  contract_version: 1;
  metric: "value_change_after_external_flows";
  grain: "selected_scope";
  scope: "portfolio" | "account";
  account_id: number | null;
  period: {
    start_date: string;
    end_date: string;
  };
  performance_currency: string;
  availability: "available" | "not_computable";
  quality: "exact" | "unavailable";
  opening_value: MoneyValue | null;
  closing_value: MoneyValue | null;
  value: MoneyValue | null;
  external_flow_summary: {
    contributions: MoneyValue | null;
    withdrawals: MoneyValue | null;
    signed_total: MoneyValue | null;
  };
  evidence: PerformanceAttributionEvidence;
  reason_codes: string[];
};

export type IncomeType = "salary" | "bonus" | "side_income" | "cashback" | "other" | string;

export type IncomeEntry = {
  actual_fact_origin?: string | null;
  id: number;
  reporting_month_id: number;
  income_type: IncomeType;
  name: string;
  gross_amount: MoneyValue | null;
  tax_amount: MoneyValue | null;
  net_amount: MoneyValue;
  received_at: string | null;
  is_recurring: boolean;
  include_in_cash_flow: boolean;
  include_in_passive_income: boolean;
  notes: string | null;
};

export type IncomeCreate = {
  reporting_month_id: number;
  income_type: string;
  name: string;
  gross_amount: MoneyValue | null;
  tax_amount: MoneyValue | null;
  net_amount: MoneyValue;
  received_at?: string | null;
  is_recurring?: boolean;
  include_in_cash_flow?: boolean;
  include_in_passive_income?: boolean;
  notes?: string | null;
};

export type IncomeUpdate = {
  income_type?: string;
  name?: string;
  gross_amount?: MoneyValue;
  tax_amount?: MoneyValue;
  net_amount?: MoneyValue;
  received_at?: string | null;
  is_recurring?: boolean;
  include_in_cash_flow?: boolean;
  include_in_passive_income?: boolean;
  notes?: string | null;
};

/** Minimal summary slice used by E04 salary editor. */
export type SalaryTaxSummary = {
  tax: MoneyValue | null;
  calculated_net: MoneyValue | null;
  parts?: Array<{ rate_bps: number; taxable: MoneyValue; tax: MoneyValue }>;
};

export type MonthSummary = {
  month: {
    id: number;
    year: number;
    month: number;
    status: string;
    snapshot_date: string;
    source: string;
  };
  salary_tax: SalaryTaxSummary;
  salary_actual_net: MoneyValue;
  coverage?: {
    mandatory_expenses: MoneyValue;
    coverage_pct: string | null;
    goal_target?: MoneyValue;
    goal_progress_pct?: string | null;
    forecast_goal_progress_pct?: string | null;
    warnings?: string[];
  };
};

export type HousingScenarios = {
  as_of: string;
  unit: "RUB";
  status: "available" | "partial" | "unavailable";
  reason_codes: string[];
  liquid_capital_net: string | null;
  mortgage_balance: string | null;
  coverage_pct: string | null;
  amount: string | null;
  estimated_value: string | null;
  property_equity: string | null;
  total_net_worth: string | null;
};

export type DashboardMortgage = {
  mortgage_balance: MoneyValue;
  coverage_pct: string | null;
  gap: MoneyValue | null;
};

export type DashboardKpis = {
  liquid_capital_net: MoneyValue | null;
  portfolio_source_coverage?: PortfolioSourceCoverage;
  liquid_capital_delta: MoneyValue | null;
  liquid_capital_delta_coverage?: PortfolioSourceCoverage | null;
  passive_income_actual: MoneyValue;
  passive_income_delta: MoneyValue | null;
  forecast_monthly_passive_income: MoneyValue;
  forecast_annual_passive_income: MoneyValue;
  passive_income_average: MoneyValue;
  passive_income_average_months: number;
  passive_income_average_complete: boolean;
  passive_income_history_start_month?: string | null;
  passive_income_average_months_used?: string[];
  goal_progress_pct: string | null;
  forecast_goal_progress_pct?: string | null;
  goal_target: MoneyValue;
  mandatory_expenses: MoneyValue;
  mandatory_expense_coverage_pct: string | null;
  actual_mandatory_expense_coverage_pct: string | null;
  mortgage_balance: MoneyValue;
  mortgage_coverage_pct: string | null;
};

export type DashboardForecast = {
  breakdown: {
    expected_deposit_interest: MoneyValue;
    expected_coupon_net: MoneyValue;
    expected_coupon_announced?: MoneyValue;
    expected_coupon_tax_unknown?: MoneyValue;
    expected_dividend_component: MoneyValue;
    other_expected_capital_income: MoneyValue;
  };
  is_approximate: boolean;
  warnings: string[];
};

export type IncomePlanForecast = {
  annual_total: MoneyValue;
  monthly_total: MoneyValue;
  breakdown: {
    expected_deposit_interest: MoneyValue;
    expected_coupon_net: MoneyValue;
    expected_coupon_announced?: MoneyValue;
    expected_coupon_tax_unknown?: MoneyValue;
    expected_dividend_component: MoneyValue;
    other_expected_capital_income: MoneyValue;
  };
  is_approximate: boolean;
  warnings: string[];
  dividend_average: MoneyValue;
  configured_start_month: string | null;
  dividend_month_keys_used: string[];
};

export type IncomePlanCoverage = {
  forecast_monthly: MoneyValue;
  actual_average: MoneyValue;
  mandatory_expenses: MoneyValue;
  coverage_pct: string | null;
  actual_mandatory_expense_coverage_pct: string | null;
  passive_income_minus_mandatory_expenses: MoneyValue;
  goal_target: MoneyValue;
  goal_progress_pct: string | null;
  is_approximate: boolean;
  warnings: string[];
};

export type IncomePlanSummary = {
  month: DashboardMonthRef;
  forecast_version: string;
  forecast: IncomePlanForecast;
  coverage: IncomePlanCoverage;
  expense_report_partial?: boolean | null;
  cash_balance: {
    total: MoneyValue;
    breakdown: {
      saving_allocations: MoneyValue;
    };
  };
  warnings: string[];
};

/** Backend-owned presentation facts for one linked liquid account and debt. */
export type DashboardLinkedPair = {
  debt_id: number;
  debt_name: string;
  debt_type: string;
  debt_balance: MoneyValue;
  account_id: number;
  account_name: string;
  account_type: string;
  account_balance: MoneyValue;
  net_contribution: MoneyValue;
};

export type DashboardLiquidCapital = {
  linked_pairs: DashboardLinkedPair[];
  portfolio_source_coverage?: PortfolioSourceCoverage | null;
};

export type CashFlowLadderEvent = {
  expected_tax_amount?: MoneyValue | null;
  is_confirmed?: boolean | null;
  short_name?: string | null;
  source_kind: "manual" | "provider" | "deposit_forecast" | string;
  source_id: number;
  expected_date: string;
  flow_type: string;
  component:
    | "coupon"
    | "dividend"
    | "deposit_interest"
    | "other_capital_income"
    | "redemption_principal"
    | string;
  account_id: number;
  account_name: string;
  instrument_id: number | null;
  instrument_name: string | null;
  expected_net_amount: MoneyValue;
  is_approximate: boolean;
  source: string;
  provider: string | null;
  provider_instrument_uid: string | null;
  provider_identity_key: string | null;
  reconciliation_id: number | null;
  counting_decision: string | null;
  linked_manual_id: number | null;
  linked_provider_payout_id: number | null;
  source_as_of_date: string | null;
};

export type CashFlowLadderMonth = {
  year: number;
  month: number;
  coupon: MoneyValue;
  dividend: MoneyValue;
  deposit_interest: MoneyValue;
  other_capital_income: MoneyValue;
  redemption_principal: MoneyValue;
  passive_income: MoneyValue;
  total_cash_flow: MoneyValue;
  is_approximate: boolean;
  items: CashFlowLadderEvent[];
};

export type UpcomingEventsWindow = {
  deposit_estimates?: {
    deposit_id: number;
    included_in_forecast: boolean;
    name: string;
    account_name: string;
    amount: MoneyValue;
  }[];
  deposit_interest_estimate?: MoneyValue;
  forecast_passive_income?: MoneyValue;
  forecast_total_cash_flow?: MoneyValue;
  days: number;
  from_date: string;
  to_date: string;
  passive_income: MoneyValue;
  redemption_principal: MoneyValue;
  total_cash_flow: MoneyValue;
  items: CashFlowLadderEvent[];
};

export type ForecastStatus =
  | "confirmed_empty"
  | "complete"
  | "partial"
  | "unavailable"
  | "unknown_rate";
type ForecastTotals = {
  dated_income: string | null;
  confirmed_income: string | null;
  estimated_income: string | null;
  deposit_estimate: string | null;
  principal: string | null;
  income: string | null;
};
export type AnnualForecast = {
  status: ForecastStatus;
  from_date: string;
  to_date_exclusive: string;
  last_known_payment: string | null;
  totals: ForecastTotals;
  months: Array<ForecastTotals & { month: string }>;
  positions: Array<{
    account_id: number;
    instrument_id: number;
    account_name: string;
    instrument_name: string;
    status: ForecastStatus;
    last_known_payment: string | null;
  }>;
  deposits: Array<{
    account_id: number;
    deposit_id: number;
    account_name: string;
    name: string;
    kind: "deposit" | "savings";
    end_date: string | null;
    rate_bps: number;
    state: string;
    included: boolean;
    amount: string | null;
    assumed_constant_rate: boolean;
  }>;
};

export type CashFlowLadder = {
  forecast?: AnnualForecast | null;
  period?: {
    from_date: string;
    to_date: string;
    source_to_date: string;
    last_checked_at: string | null;
    unknown_months: string[];
    unresolved_dates?: string[];
    earlier_unresolved_dates?: string[];
    passive_income: MoneyValue;
    redemption_principal: MoneyValue;
    deposit_interest: MoneyValue;
    final_month_items: CashFlowLadderEvent[];
    earlier_items: CashFlowLadderEvent[];
  } | null;
  as_of_date: string;
  forecast_version: string;
  months: CashFlowLadderMonth[];
  upcoming_14_days: UpcomingEventsWindow;
  upcoming_30_days: UpcomingEventsWindow;
  warnings: string[];
};

export type DashboardMonthRef = {
  id: number;
  year: number;
  month: number;
  status: string;
  snapshot_date: string;
  source: string;
};

/** One point of the closed-month capital history (D07 historical_series). */
export type CapitalHistoryPoint = {
  year: number;
  month: number;
  reporting_month_id: number;
  liquid_capital_net: MoneyValue | null;
  portfolio_source_coverage?: PortfolioSourceCoverage;
  passive_income_actual: MoneyValue;
};

/** One liquid-asset class slice (E14 allocation: cash/deposits/stocks/bonds/gold_other). */
export type AssetAllocationPoint = {
  asset_class: string;
  amount: MoneyValue;
};

export type PortfolioSourceCoverage = {
  status: "complete" | "partial" | "unavailable";
  reason_codes: string[];
  missing_account_ids: number[];
  source_account_financial_coverage?: {
    status: "complete" | "partial";
    reason_codes: string[];
    account_ids: number[];
    intake_count: number;
  } | null;
};

/** One closed-month point from the read-only Analytics capital-composition API. */
export type CapitalCompositionPoint = {
  reporting_month_id: number;
  year: number;
  month: number;
  snapshot_date: string;
  allocation: AssetAllocationPoint[];
  liquid_assets_total: MoneyValue | null;
  included_debts: MoneyValue;
  liquid_capital_net: MoneyValue | null;
  portfolio_source_coverage?: PortfolioSourceCoverage;
  /** Returned by `/api/analytics/capital-composition` for every point (ADR 0007). */
  linked_pair_assets: MoneyValue;
  linked_pair_debts: MoneyValue;
  linked_pair_net_contribution: MoneyValue;
};

export type CapitalCompositionHistory = {
  asset_classes: string[];
  points: CapitalCompositionPoint[];
};

export type ClosedReportSnapshot = CapitalCompositionPoint & {
  status: "closed";
  linked_pair_assets: MoneyValue;
  linked_pair_debts: MoneyValue;
  linked_pair_net_contribution: MoneyValue;
};

export type MonthlyCapitalChange = {
  reporting_month_id: number;
  previous_reporting_month_id: number | null;
  period_start: string;
  period_end: string;
  component_basis: "known_subtotals";
  breakdown: {
    start: MoneyValue;
    external_net: MoneyValue;
    investment_result: MoneyValue;
    other_changes: MoneyValue;
    unexplained: MoneyValue;
    end: MoneyValue;
  } | null;
  reason_codes: string[];
  /** Additive bridge through the month's flow; absent on older servers. */
  flow_breakdown?: CapitalFlowBreakdown | null;
  context_hints?: CapitalChangeHint[];
};

export type CapitalChangeComponent = {
  /** Null when any item is unknown; known_subtotal keeps the proven part. */
  amount: MoneyValue | null;
  known_subtotal: MoneyValue;
  items: {
    account_id: number;
    instrument_id: number | null;
    amount: MoneyValue | null;
    reason_codes: string[];
    /** Plain-language next step when the item is unknown; absent on older servers. */
    unavailable_hint?: string | null;
    source_reason_codes?: string[];
  }[];
  reason_codes: string[];
};

export type BrokerCheck = {
  statement_opening: MoneyValue | null;
  statement_closing: MoneyValue | null;
  statement_growth: MoneyValue | null;
  payouts_in_flow: MoneyValue;
  contributions: MoneyValue | null;
  withdrawals: MoneyValue | null;
  adjustment: MoneyValue | null;
  fees: MoneyValue | null;
  gifts: MoneyValue | null;
  movements: { day: string; amount: MoneyValue; kind: string; confirmed: boolean }[];
  transfers: {
    day: string;
    amount: MoneyValue | null;
    bank_matched: boolean;
    internal: boolean;
    pending: boolean;
  }[];
  incoming_difference: MoneyValue | null;
  outgoing_difference: MoneyValue | null;
  market: MoneyValue | null;
  valuation_difference: MoneyValue | null;
  residual: MoneyValue | null;
  hint: string | null;
};

export type BalanceCheck = {
  name: string;
  opening: MoneyValue | null;
  closing: MoneyValue | null;
  change: MoneyValue | null;
  broker: BrokerCheck | null;
};

export type CapitalCheck = {
  needs_review: boolean;
  assets_change: MoneyValue;
  debt_effect: MoneyValue;
  accounts: BalanceCheck[];
  debts: BalanceCheck[];
  excluded_debts: BalanceCheck[];
  gold: {
    name: string;
    opening_price_date: string | null;
    closing_price_date: string | null;
    covered_from: string | null;
    covered_to: string | null;
    opening: MoneyValue | null;
    closing: MoneyValue | null;
    purchases: MoneyValue | null;
    sales: MoneyValue | null;
    separate_fees: MoneyValue | null;
    result: MoneyValue | null;
    hint: string | null;
  }[];
  broker_residual: MoneyValue | null;
  remaining_residual: MoneyValue | null;
};

export type CapitalFlowBreakdown = {
  basis: "monthly_flow_v1";
  start: MoneyValue;
  monthly_flow: MoneyValue;
  investment_market_change: CapitalChangeComponent;
  physical_gold_revaluation: CapitalChangeComponent;
  investment_valuation_difference?: CapitalChangeComponent;
  unexplained: MoneyValue;
  unexplained_hint?: string | null;
  end: MoneyValue;
  reconciliation?: CapitalCheck | null;
};

export type CapitalChangeHint = {
  reason_code: "card_debt_growth_exceeds_recorded_expenses";
  card_debt_growth: MoneyValue;
  recorded_expenses: MoneyValue;
};

export type ClosedReportComparison = {
  comparison_basis: "latest_closed_to_previous_closed";
  availability: "available" | "previous_closed_report_unavailable" | "no_closed_report";
  asset_classes: string[];
  current: ClosedReportSnapshot | null;
  previous: ClosedReportSnapshot | null;
  asset_class_deltas: AssetAllocationPoint[] | null;
  liquid_assets_total_delta: MoneyValue | null;
  included_debts_delta: MoneyValue | null;
  liquid_capital_net_delta: MoneyValue | null;
  liquid_capital_net_delta_coverage?: PortfolioSourceCoverage | null;
  /** Change against a positive previous closed base, percentage points (backend HALF_UP). */
  liquid_capital_net_delta_pct?: string | null;
  linked_pair_assets_delta: MoneyValue | null;
  linked_pair_debts_delta: MoneyValue | null;
  linked_pair_net_contribution_delta: MoneyValue | null;
  net_liquid_capital_reconciles: boolean | null;
  explanation: CapitalChangeExplanation | null;
  capital_change?: MonthlyCapitalChange | null;
  /** Only alongside a monthly flow bridge. Its existing component gaps still apply. */
  growth_sources?: {
    personal_savings: MoneyValue;
    passive_income_in_flow?: MoneyValue;
    investment_and_passive_income_known_subtotal: MoneyValue;
  };
  spending_context?: {
    month: string;
    coverage_kind: "statement_only" | "manual_only" | "statement_and_manual";
    includes_report_entries?: boolean;
    partial: boolean;
    status: "available" | "needs_review" | "pending";
    expense_delta: MoneyValue | null;
    adjusted_unexplained: MoneyValue | null;
    adjusted_monthly_flow?: MoneyValue | null;
    adjusted_personal_savings?: MoneyValue | null;
  } | null;
};

export type LinkedPairEndpoint = {
  debt_id: number;
  debt_name: string;
  account_balance: MoneyValue;
  debt_balance: MoneyValue;
  net_contribution: MoneyValue;
};

export type CapitalChangeExplanation = {
  pairs: {
    account_id: number;
    account_name: string;
    previous: LinkedPairEndpoint;
    current: LinkedPairEndpoint;
    net_contribution_delta: MoneyValue;
  }[];
  noncomparable_account_ids: number[];
  residual_asset_class_deltas: AssetAllocationPoint[];
  residual_debt_contribution_delta: MoneyValue;
  reconciles: boolean;
};

export type PassiveIncomeHistoryPoint = {
  reporting_month_id: number;
  year: number;
  month: number;
  snapshot_date: string;
  passive_income_actual: MoneyValue;
  included_in_average_window: boolean;
};

export type PassiveIncomeAverage = {
  average: MoneyValue;
  count_months: number;
  target_window_months: number;
  is_complete_12m: boolean;
  configured_start_month: string | null;
  months_used: string[];
};

export type PassiveIncomeBreakdown = {
  deposit_interest: MoneyValue;
  bond_coupons: MoneyValue;
  dividends: MoneyValue;
  other_capital_income: MoneyValue;
  total_net_passive_income: MoneyValue;
};

export type PassiveIncomeSelectedReport = {
  reporting_month_id: number;
  year: number;
  month: number;
  snapshot_date: string;
  passive_income_actual: MoneyValue;
  breakdown: PassiveIncomeBreakdown;
};

export type PassiveIncomeHistory = {
  points: PassiveIncomeHistoryPoint[];
  average: PassiveIncomeAverage;
  latest_closed_report_id: number | null;
  selected_report: PassiveIncomeSelectedReport | null;
};

/** Monetary result per account (E15): realized cash income + unrealized result. */
export type AccountResultPoint = {
  account_id: number;
  account_name: string;
  account_type: string;
  cash_income: MoneyValue;
  unrealized_result: MoneyValue | null;
};

/** Monetary result per instrument class (E15). */
export type InstrumentClassResultPoint = {
  instrument_type: string;
  market_value: MoneyValue | null;
  cost_basis: MoneyValue | null;
  unrealized_result: MoneyValue | null;
  realized_result: MoneyValue;
};

export type DashboardSlice = {
  month?: DashboardMonthRef;
  kpis?: DashboardKpis;
  summary?: {
    month?: DashboardMonthRef;
    coverage?: MonthSummary["coverage"];
    forecast: DashboardForecast;
    liquid_capital?: DashboardLiquidCapital;
    capital_change?: MonthlyCapitalChange | null;
  };
  mortgage: DashboardMortgage;
  housing?: HousingScenarios;
  historical_series?: CapitalHistoryPoint[];
  asset_allocation?: AssetAllocationPoint[];
  asset_allocation_delta?: AssetAllocationPoint[];
  result_by_account?: AccountResultPoint[];
  result_by_instrument_class?: InstrumentClassResultPoint[];
  warnings?: string[];
  calculation_version?: string;
  cash_flow_ladder?: CashFlowLadder | null;
};

export type Account = {
  id: number;
  name: string;
  account_type: string;
  status: string;
  external_code: string | null;
  include_in_capital: boolean;
  include_in_returns: boolean;
  notes: string | null;
};

export type DepositSnapshot = {
  id: number;
  reporting_month_id: number;
  account_id: number;
  name: string;
  deposit_type: "deposit" | "savings" | string;
  balance: MoneyValue;
  annual_rate: string;
  expected_monthly_interest: MoneyValue;
  actual_interest_received: MoneyValue;
  notes: string | null;
  updated_at: string;
};

export type DepositCreate = {
  reporting_month_id: number;
  account_id: number;
  name: string;
  deposit_type: string;
  balance: MoneyValue;
  annual_rate: string;
  actual_interest_received?: MoneyValue;
  notes?: string | null;
};

export type DepositUpdate = {
  name?: string;
  deposit_type?: string;
  balance?: MoneyValue;
  annual_rate?: string;
  actual_interest_received?: MoneyValue;
  notes?: string | null;
};

export type CashBalance = {
  id: number;
  reporting_month_id: number;
  /** Optional row context only (migration 0032); R07-06A keeps cash unassigned. */
  account_id: number | null;
  name: string;
  amount: MoneyValue;
  currency: string;
  include_in_capital: boolean;
  notes: string | null;
};

export type CashBalanceCreate = {
  reporting_month_id: number;
  name: string;
  amount: MoneyValue;
  currency?: string;
  include_in_capital?: boolean;
  notes?: string | null;
};

export type CashBalanceUpdate = {
  name?: string;
  amount?: MoneyValue;
  currency?: string;
  include_in_capital?: boolean;
  notes?: string | null;
};

export type CashTotal = {
  reporting_month_id: number;
  total: MoneyValue;
  total_in_capital: MoneyValue;
};

export type Instrument = {
  short_name?: string | null;
  id: number;
  name: string;
  instrument_type: string;
  isin: string | null;
  ticker: string | null;
  moex_secid: string | null;
  currency: string;
  nominal_value: MoneyValue | null;
  is_active: boolean;
  manual_price_allowed: boolean;
  notes: string | null;
};

export type InstrumentCleanupReference = {
  kind: string;
  lifecycle: string;
  count: number;
  month_labels: string[];
};

export type InstrumentCleanupDuplicate = {
  instrument_id: number;
  name: string;
  basis: string;
};

export type InstrumentCleanup = {
  instrument_id: number;
  can_delete: boolean;
  status: string;
  reason_code: string;
  message: string;
  references: InstrumentCleanupReference[];
  active_duplicates: InstrumentCleanupDuplicate[];
};

export type InstrumentCreate = {
  name: string;
  instrument_type: string;
  isin?: string | null;
  ticker?: string | null;
  currency?: string;
  is_active?: boolean;
  manual_price_allowed?: boolean;
};

export type MarketMappingState = "unmapped" | "mapped" | "excluded";

export type MarketIdentity = {
  provider: string;
  provider_instrument_id: string;
  provider_venue_id: string | null;
};

export type MarketIdentityWrite = {
  provider: string;
  provider_instrument_id: string;
  provider_venue_id: string | null;
  isin?: string | null;
};

export type InstrumentMarketMapping = {
  instrument_id: number;
  state: MarketMappingState;
  identity: MarketIdentity | null;
  instrument_isin: string | null;
  legacy_moex_secid: string | null;
};

export type MarketDiscoverCandidate = {
  provider: string;
  provider_instrument_id: string;
  provider_venue_id: string | null;
  instrument_kind: string;
  isin: string | null;
  name?: string | null;
  ticker?: string | null;
  class_code?: string | null;
  exchange?: string | null;
  api_trade_available?: boolean | null;
  position_uid?: string | null;
};

export type MarketDiscoverRejected = {
  provider_instrument_id: string;
  candidate_isin: string;
  expected_isin: string;
  reason: string;
};

export type MarketDiscoverResult = {
  status: QuotePreviewStatus;
  message: string | null;
  candidates: MarketDiscoverCandidate[];
  rejected: MarketDiscoverRejected[];
};

export type QuotePreviewStatus =
  | "ok"
  | "stale"
  | "unmapped"
  | "excluded"
  | "unsupported"
  | "ambiguous"
  | "unavailable"
  | "network_error"
  | "malformed_response";

export type QuoteFailureReason =
  | "token_unavailable"
  | "provider_network"
  | "quote_unavailable"
  | "unsupported"
  | "malformed"
  | "unmapped"
  | "excluded"
  | "ambiguous";

export type QuotePreviewRow = {
  short_name?: string | null;
  position_snapshot_id: number;
  account_id: number;
  instrument_id: number;
  instrument_name: string;
  instrument_type: string;
  mapping_state: MarketMappingState;
  identity: MarketIdentity | null;
  current_market_price_per_unit: MoneyValue;
  current_price_date: string;
  current_price_source: string;
  proposed_market_price_per_unit: MoneyValue | null;
  proposed_price_date: string | null;
  proposed_quote_kind: "last" | "history" | null;
  proposed_raw_price: string | null;
  proposed_raw_price_basis: "R" | "F" | null;
  fetched_at_utc: string | null;
  freshness_status: QuotePreviewStatus | null;
  status: QuotePreviewStatus;
  failure_reason: QuoteFailureReason | null;
  message: string | null;
  apply_allowed: boolean;
};

export type QuotePreview = {
  preview_id?: string | null;
  reporting_month_id: number;
  month_status: ReportingMonthStatus;
  target_date: string;
  month_editable: boolean;
  batch_error: string | null;
  batch_error_reason: QuoteFailureReason | null;
  rows: QuotePreviewRow[];
};

export type QuoteApplyRowRequest = {
  position_snapshot_id: number;
  accept_stale: boolean;
  expected_market_price_per_unit: MoneyValue;
  expected_price_date: string;
  expected_identity: MarketIdentity;
  expected_quote_kind: "last" | "history" | null;
};

export type QuoteApplyResult = {
  reporting_month_id: number;
  applied_count: number;
  rows: Array<{
    position_snapshot_id: number;
    market_price_per_unit: MoneyValue;
    market_value: MoneyValue;
    unrealized_result: MoneyValue;
    accrued_interest: MoneyValue | null;
    price_date: string;
    price_source: string;
    freshness: string;
  }>;
};

export type PositionSnapshot = {
  short_name?: string | null;
  id: number;
  reporting_month_id: number;
  account_id: number;
  instrument_id: number;
  historical_instrument_type?: HistoricalInstrumentType | null;
  quantity: string;
  average_cost_per_unit: MoneyValue | null;
  market_price_per_unit: MoneyValue | null;
  market_value: MoneyValue;
  cost_basis: MoneyValue | null;
  unrealized_result: MoneyValue | null;
  all_time_result?: {
    amount: MoneyValue | null;
    as_of: string | null;
    period_start: string | null;
    status: "supported" | "provisional" | "partial" | "unavailable";
    reason_codes: string[];
  } | null;
  accrued_interest: MoneyValue | null;
  price_source: string;
  price_date: string;
  price_carry_reason?: "frozen" | "last_known" | "verified_date" | null;
  previous_price_same_date?: MoneyValue | null;
  notes: string | null;
  updated_at: string;
  native_contract_version?: number | null;
  source_import_id?: number | null;
  source_row_key?: string | null;
  bond_nkd_basis?: "unknown" | "included" | "excluded" | "not_applicable";
};

export type PositionCreate = {
  reporting_month_id: number;
  account_id: number;
  instrument_id: number;
  quantity: string;
  average_cost_per_unit: MoneyValue;
  market_price_per_unit: MoneyValue;
  accrued_interest?: MoneyValue | null;
  price_source?: string;
  price_date: string;
  price_carry_reason?: PositionSnapshot["price_carry_reason"];
  notes?: string | null;
};

export type PositionUpdate = {
  historical_instrument_type?: HistoricalInstrumentType | null;
  quantity?: string;
  average_cost_per_unit?: MoneyValue;
  market_price_per_unit?: MoneyValue;
  accrued_interest?: MoneyValue | null;
  price_source?: string;
  price_date?: string;
  price_carry_reason?: PositionSnapshot["price_carry_reason"];
  notes?: string | null;
};

export type HistoricalInstrumentType = "stock" | "bond" | "gold" | "fund" | "currency";

export type StatementLink = {
  applied_statement_event_id: number;
  link_mode: "statement_created" | "linked_existing";
  status: "active" | "retracted";
};

export type InvestmentFlow = {
  short_name?: string | null;
  id: number;
  reporting_month_id: number;
  account_id: number;
  instrument_id: number | null;
  flow_type: string;
  event_date: string;
  gross_amount: MoneyValue | null;
  tax_amount: MoneyValue | null;
  commission_amount: MoneyValue | null;
  net_amount: MoneyValue;
  currency: string;
  source: string;
  notes: string | null;
  statement_link?: StatementLink | null;
  amount_basis?: "gross_components" | "broker_statement_net_v1";
  source_import_id?: number | null;
  source_row_key?: string | null;
};

export type InvestmentFlowCreate = {
  reporting_month_id: number;
  account_id: number;
  flow_type: string;
  event_date: string;
  gross_amount: MoneyValue;
  tax_amount?: MoneyValue;
  commission_amount?: MoneyValue;
  net_amount: MoneyValue;
  instrument_id?: number | null;
  currency?: string;
  source: string;
  notes?: string | null;
};

export type InvestmentFlowUpdate = {
  flow_type?: string;
  event_date?: string;
  gross_amount?: MoneyValue;
  tax_amount?: MoneyValue;
  commission_amount?: MoneyValue;
  net_amount?: MoneyValue;
  instrument_id?: number | null;
  currency?: string;
  source?: string;
  notes?: string | null;
};

export type ExpectedFlow = {
  short_name?: string | null;
  id: number;
  reporting_month_id: number;
  account_id: number;
  instrument_id: number;
  flow_type: string;
  expected_date: string;
  gross_amount: MoneyValue;
  expected_tax_amount: MoneyValue | null;
  expected_net_amount: MoneyValue;
  currency: string;
  source: string;
  source_as_of_date: string;
  forecast_version: string;
  is_confirmed: boolean;
  is_approximate: boolean;
  notes: string | null;
};

/** One expected payout inside a calendar month (E16). */
export type ExpectedCalendarItem = {
  short_name?: string | null;
  id: number;
  expected_date: string;
  flow_type: string;
  account_name: string;
  instrument_name: string | null;
  expected_net_amount: MoneyValue;
  is_confirmed: boolean;
  is_approximate: boolean;
  source: string;
};

/** Aggregated expected payouts for one calendar month (E16). */
export type ExpectedCalendarMonth = {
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
  items: ExpectedCalendarItem[];
};

export type ExpectedFlowCreate = {
  reporting_month_id: number;
  account_id: number;
  instrument_id: number;
  flow_type: string;
  expected_date: string;
  gross_amount: MoneyValue;
  expected_tax_amount?: MoneyValue | null;
  expected_net_amount?: MoneyValue | null;
  currency?: string;
  source: string;
  source_as_of_date: string;
  forecast_version: string;
  is_confirmed?: boolean;
  notes?: string | null;
};

export type ExpenseEntry = {
  actual_fact_origin?: string | null;
  id: number;
  reporting_month_id: number;
  category: string;
  amount: MoneyValue;
  expense_type: string;
  is_recurring: boolean;
  notes: string | null;
};

export type ExpenseUpdate = {
  category?: string;
  amount?: MoneyValue;
  expense_type?: string;
  is_recurring?: boolean;
  notes?: string | null;
};

export type SavingAllocation = {
  actual_fact_origin?: string | null;
  id: number;
  reporting_month_id: number;
  destination: string;
  amount: MoneyValue;
  notes: string | null;
};

export type SavingUpdate = {
  destination?: string;
  amount?: MoneyValue;
  notes?: string | null;
};

export type DebtEntry = {
  id: number;
  reporting_month_id: number;
  debt_type: string;
  name: string;
  current_balance: MoneyValue;
  include_in_liquid_capital: boolean;
  linked_account_id: number | null;
  annual_rate: string | null;
  next_due_date: string | null;
  contract_end_date: string | null;
  notes: string | null;
};

export type DebtUpdate = {
  debt_type?: string;
  name?: string;
  current_balance?: MoneyValue;
  include_in_liquid_capital?: boolean;
  annual_rate?: string | null;
  next_due_date?: string | null;
  contract_end_date?: string | null;
  notes?: string | null;
};

export type PropertySnapshot = {
  id: number;
  reporting_month_id: number;
  name: string;
  estimated_value: MoneyValue;
  mortgage_balance: MoneyValue;
  monthly_payment: MoneyValue;
  mortgage_annual_rate: string | null;
  notes: string | null;
};

export type PropertyUpdate = {
  confirm_balance?: boolean;
  name?: string;
  estimated_value?: MoneyValue;
  mortgage_balance?: MoneyValue;
  monthly_payment?: MoneyValue;
  mortgage_annual_rate?: string | null;
  notes?: string | null;
};

export type PlannedBudgetLine = {
  id: number;
  reporting_month_id: number;
  category: string;
  planned_amount: MoneyValue;
  expense_type: string;
  notes: string | null;
};

export type PlannedBudgetUpdate = {
  category?: string;
  planned_amount?: MoneyValue;
  expense_type?: string;
  notes?: string | null;
};

export type PlanVsActualRow = {
  category: string;
  expense_type: string;
  planned: MoneyValue | null;
  actual: MoneyValue | null;
};

export type MonthlyComment = {
  id: number;
  reporting_month_id: number;
  position: number;
  text: string;
};

export type IisProfile = {
  id: number;
  account_id: number;
  iis_type: string;
  opened_at: string;
  eligible_close_at: string | null;
  notes: string | null;
};

export type IisContribution = {
  id: number;
  account_id: number;
  tax_year: number;
  amount: MoneyValue;
  is_target_reached: boolean;
  notes: string | null;
};

export type TaxBenefit = {
  id: number;
  account_id: number;
  tax_year: number;
  benefit_type: string;
  status: string;
  amount: MoneyValue;
  received_at: string | null;
  notes: string | null;
};

export type TaxIisPlannerBracket = {
  threshold_from: MoneyValue;
  threshold_to: MoneyValue | null;
  rate_bps: number;
};

export type TaxIisPlannerSalaryTax = {
  tax_year: number | null;
  history_complete: boolean;
  history_coverage: "complete" | "unavailable";
  available: boolean;
  opening_context_available: boolean;
  taxable_gross_ytd: MoneyValue | null;
  current_marginal_bracket: TaxIisPlannerBracket | null;
  current_marginal_rate_bps: number | null;
  next_threshold: MoneyValue | null;
  distance_to_next_threshold: MoneyValue | null;
  tax_bracket_source: string | null;
  warning_codes: string[];
};

export type TaxIisPlannerContribution = {
  tax_year: number;
  amount: MoneyValue;
  is_target_reached: boolean;
};

export type TaxIisPlannerBenefitTotals = {
  planned: MoneyValue;
  submitted: MoneyValue;
  received: MoneyValue;
  rejected: MoneyValue;
};

export type TaxIisPlannerAccount = {
  account_id: number;
  account_name: string;
  iis_type: string;
  opened_at: string;
  eligible_close_at: string | null;
  contributions_by_tax_year: TaxIisPlannerContribution[];
  tax_benefits: TaxIisPlannerBenefitTotals;
  tax_benefits_by_tax_year?: ({ tax_year: number } & Record<
    keyof TaxIisPlannerBenefitTotals,
    MoneyValue | null
  >)[];
};

export type TaxIisPlanner = {
  contract_version: string;
  tax_year: number | null;
  as_of: {
    reporting_month: ReportingMonth | null;
    selection_reason: string;
  };
  salary_tax: TaxIisPlannerSalaryTax;
  iis_accounts: TaxIisPlannerAccount[];
  warnings: string[];
};

export type FreshnessStatus =
  | "current"
  | "stale"
  | "mixed"
  | "unavailable"
  | "unknown"
  | "not_applicable"
  | "missing";

export type FreshnessReason = {
  code: string;
  severity: "info" | "warning" | string;
  message: string;
};

export type FreshnessCoverage = {
  row_count: number;
  current_count: number;
  stale_count: number;
  unavailable_count: number;
  unknown_count: number;
  missing_count: number;
  manual_count: number;
  provider_count: number;
};

export type FreshnessItem = {
  item_kind: string;
  label: string;
  freshness_status: FreshnessStatus;
  source_kind: string;
  source_timestamp_kind: string;
  source_date: string | null;
  source_datetime: string | null;
  fetched_at: string | null;
  import_apply_time: string | null;
  local_edit_time: string | null;
  reason_codes: string[];
  account_name: string | null;
  instrument_name: string | null;
  short_name?: string | null;
};

export type FreshnessFamily = {
  family_id: string;
  title: string;
  status: FreshnessStatus;
  providers: string[];
  coverage: FreshnessCoverage;
  reasons: FreshnessReason[];
  items: FreshnessItem[];
};

export type FreshnessProvenanceSummary = {
  reporting_month: ReportingMonth;
  evaluated_on: string;
  quote_valuation_target_date: string;
  generated_at: string;
  families: FreshnessFamily[];
  reasons: FreshnessReason[];
  providers: string[];
};
