import { apiMultipart, apiRequest } from "./client";

export type MoneyOccurrence = { import_id: number; section: "money"; ordinal: number };
export type MoneyDecision = {
  role: "coupon" | "dividend" | "account_funding" | "trade";
  seed: MoneyOccurrence;
  operation?: "accept" | "corroborate" | "reaffirm";
  instrument_id?: number;
  investment_cash_flow_id?: number;
  coupon_claims?: {
    reference: string;
    review_context_digest: string;
    actual_coupon_payment: boolean;
    exact_row_instrument_link: boolean;
    complete_occurrence_set_is_one_event: boolean;
    existing_target_is_same_payment: boolean;
  };
  dividend_claims?: {
    reference: string;
    independent_net_basis_reference: string;
    review_context_digest: string;
    actual_ordinary_stock_dividend: boolean;
    exact_row_stock_link: boolean;
    complete_occurrence_set_is_one_event: boolean;
    posted_amount_is_final_net_credit: boolean;
    withholding_is_embedded_not_additional_cash_leg: boolean;
    existing_target_is_same_payment: boolean;
  };
  owner_flow_intent?: Record<string, unknown>;
  trade_id?: number;
  expected_trade_revision?: number;
  trade_claims?:
    | {
        proof_variant: "stock_buy_separate_fee_v1";
        reference: string;
        basis_reference: string;
        review_context_digest: string;
        exact_row_settled_buy_link: boolean;
        complete_occurrence_set_is_one_event: boolean;
        fee_separately_charged: boolean;
        native_total_basis_independently_proved: boolean;
        native_total_basis: "excludes_separate_fee";
      }
    | {
        reference: string;
        review_context_digest: string;
        exact_row_settled_buy_link: boolean;
        complete_occurrence_set_is_one_event: boolean;
        nkd_separately_posted: boolean;
        fee_separately_charged: boolean;
        native_total_basis_independently_proved: boolean;
        native_total_basis: "includes_paid_nkd" | "excludes_paid_nkd";
      };
};
export type MoneyIntent = {
  contract_version: "broker_money_v1" | "broker_money_v2";
  base_request_id: string;
  reporting_month_id: number;
  account_id: number;
  money_decisions: MoneyDecision[];
};

const ownerCashClaimNames = [
  "original_row_identifiable",
  "posted_cash_date_confirmed",
  "signed_cash_convention_confirmed",
  "owner_capital_crossing",
  "not_income_tax_promotion_or_internal_cash",
  "not_settlement_or_commission",
  "cash_not_in_kind",
  "not_tracked_account_transfer",
  "counterparty_outside_account_boundary",
  "complete_occurrence_set_is_one_event",
] as const;

export function ownerCashClaimsFor(
  plan: { source_set_fingerprint: string; review_context_digest: string },
  reference = "desktop-account-boundary-review",
) {
  return {
    provenance_kind: "owner_attested_source_row",
    reference,
    direction: "contribution",
    source_set_fingerprint: plan.source_set_fingerprint,
    review_context_digest: plan.review_context_digest,
    ...Object.fromEntries(ownerCashClaimNames.map((name) => [name, true])),
  };
}
export type MoneyPreview = {
  contract_version: "broker_money_v1" | "broker_money_v2";
  confirmation_digest: string;
  account_id: number;
  reporting_month_id: number;
  base_request_id: string;
  can_apply: boolean;
  expected_effects?: {
    new_coupon_facts: number;
    new_account_flow_facts: number;
    selected_coupon_net_minor: string | null;
    new_dividend_facts?: number;
    selected_dividend_net_minor?: string | null;
  };
  blockers: string[];
  exceptions: string[];
  sources: { import_id: number; original_required?: boolean; source: Record<string, string> }[];
  inventory: {
    occurrence: MoneyOccurrence;
    candidate_kind: string;
    s1_kind?: string;
    trade_identity?: string | null;
    funding_source_tracked?: boolean;
    description: string;
    date: string;
    signed_amount: string;
    currency: string;
    reasons: string[];
  }[];
  trade_choices?: {
    trade_id: number;
    ids: string[];
    source_identity: string;
    instrument_id: number;
    instrument_type?: string;
    core: { isin: string; trade_time: string; trade_amount: string; quantity: string };
    revision: Record<string, string | null> | null;
  }[];
  decisions: {
    decision: MoneyDecision;
    occurrences: MoneyOccurrence[];
    target_id: string | number | null;
    action: string;
    blockers: string[];
    review_context_digest?: string;
    owner_flow_intent?: Record<string, unknown>;
    funding_source?: { last_four: string };
    funding_source_automatic?: boolean;
    h2_plan?: { source_set_fingerprint: string; review_context_digest: string } | null;
    competing_payouts?: Record<string, string | null>[];
    native_ids?: string[];
    cash_proof?: { signed_minor: Record<string, string> } | null;
    cash_review?: Record<string, string | null>;
  }[];
};
export type MoneyPreparationRow = {
  occurrence: MoneyOccurrence;
  classification: string;
  status: "prepared" | "needs_confirmation";
  requires_confirmation: boolean;
  review_findings: string[];
  existing_payout_candidate_ids: number[];
  reason_codes: string[];
};
export type MoneyPreparation = {
  contract_version: "broker_money_preparation_v1";
  intent: MoneyIntent;
  rows: MoneyPreparationRow[];
  preview: MoneyPreview;
  can_apply: boolean;
};
export type MoneyTarget = {
  role: "coupon" | "dividend" | "account_funding" | "trade" | "account_fee" | "broker_bonus";
  target_id: string | number;
  facts: Record<string, string | null> | null;
  components?: Record<string, string | null>;
  effective: boolean;
  exceptions: string[];
  h2?: { account_scope: { status: string }; portfolio_scope: { status: string } };
  trade_revision?: Record<string, string | null>;
  cash_proof?: {
    proof_variant?:
      | "stock_buy_separate_fee_v1"
      | "bond_source_caption_v1"
      | "statement_non_bond_separate_fee_v1";
    signed_minor?: Record<string, string>;
    claims?: { native_total_basis: string; basis_reference?: string };
    nkd_leg?: { source_amount: string | null; direction: "debit" | "credit" };
  };
};
export type MoneyReadback = {
  contract_version: "broker_money_v1" | "broker_money_v2" | "broker_money_v3";
  request_id: string;
  confirmation_digest: string;
  base_request_id: string;
  account_id: number;
  reporting_month_id: number;
  targets: MoneyTarget[];
  current_targets?: MoneyTarget[];
  accepted: unknown;
  exceptions: string[];
  bookkeeping_ready: boolean;
};

export type BrokerSourceMoneyGuard = {
  intake_id: number;
  import_id: number;
  ordinal: number;
  expected_instrument_id?: number;
};

function form(
  files: File[],
  intent: unknown,
  field: "intent" | "confirmation",
  sourceGuard?: BrokerSourceMoneyGuard,
) {
  const data = new FormData();
  files.forEach((file, index) => {
    data.append(index === 0 ? "file" : "originals", file);
  });
  data.append(field, JSON.stringify(intent));
  if (sourceGuard) {
    data.append("source_intake_id", String(sourceGuard.intake_id));
    data.append("source_import_id", String(sourceGuard.import_id));
    data.append("source_occurrence_ordinal", String(sourceGuard.ordinal));
    if (sourceGuard.expected_instrument_id !== undefined)
      data.append("source_expected_instrument_id", String(sourceGuard.expected_instrument_id));
  }
  return data;
}
export function previewBrokerMoney(files: File[], intent: MoneyIntent) {
  return apiMultipart<MoneyPreview>("/api/broker-months/preview", form(files, intent, "intent"));
}
export function prepareBrokerMoney(file: File, intent: MoneyIntent) {
  return apiMultipart<MoneyPreparation>(
    "/api/broker-months/money-prepare",
    form([file], intent, "intent"),
  );
}
export function applyBrokerMoney(
  files: File[],
  intent: MoneyIntent,
  digest: string,
  requestId: string,
  sourceGuard?: BrokerSourceMoneyGuard,
) {
  return apiMultipart<MoneyReadback>(
    "/api/broker-months/apply",
    form(
      files,
      {
        ...intent,
        confirmation_digest: digest,
        request_id: requestId,
      },
      "confirmation",
      sourceGuard,
    ),
  );
}
export function readBrokerMoney(requestId: string) {
  return apiRequest<MoneyReadback>(`/api/broker-months/${encodeURIComponent(requestId)}`);
}

export type StatementMoneyPreview = Pick<MoneyPreview, "can_apply"> & {
  confirmation_digest: string;
  existing_request_id?: string;
  intent: { base_request_id: string; reporting_month_id: number; account_id: number };
};

export function previewStatementMoney(file: File, baseRequestId: string) {
  return apiMultipart<StatementMoneyPreview>(
    "/api/broker-months/statement-evidence/preview",
    form([file], { base_request_id: baseRequestId }, "intent"),
  );
}

export function applyStatementMoney(file: File, baseRequestId: string, digest: string, id: string) {
  return apiMultipart<MoneyReadback>(
    "/api/broker-months/statement-evidence/apply",
    form(
      [file],
      { base_request_id: baseRequestId, confirmation_digest: digest, request_id: id },
      "confirmation",
    ),
  );
}
