import { apiMultipart, apiRequest } from "./client";

export type BrokerSourceIssue = {
  code: string;
  isin?: string | null;
  name?: string | null;
  source_account?: string | null;
  date?: string | null;
  quantity?: string | null;
  amount?: string | null;
  currency?: string | null;
  section?: string;
  ordinal?: number;
};
export type BrokerSourceOperation = {
  occurrence: { import_id: number; section: "money"; ordinal: number };
  description: string;
  account_id: number | null;
  date: string | null;
  signed_amount: string | null;
  currency: string | null;
  classification: string;
  instrument_id?: number | null;
  reason: string;
  action: "accept" | "account" | "instrument" | "review";
  narrative?: string | null;
  security_reg_number?: string | null;
  security_issuer?: string | null;
};

export type BrokerSource = {
  intake_id: number | null;
  receipt_seq?: number;
  document_sha256: string;
  filename?: string | null;
  filename_digest: string;
  filename_account?: string;
  account_id?: number | null;
  kind: "mybroker_xml" | "income_pdf" | "investment_pdf";
  slot: string;
  source_accounts: string[];
  covered_from: string;
  covered_to: string;
  state: "file_saved" | "needs_decision" | "financial_data_accepted";
  exceptions: string[];
  review_issues?: BrokerSourceIssue[];
  operation_issues?: BrokerSourceOperation[];
  money_decisions?: { ordinal: number; classification: string; status: "confirmed" }[];
  information_codes?: string[];
  row_count?: number;
  accepted_count?: number | null;
  xml_count?: number | null;
  xml_linked_count?: number | null;
  proof_state?: "current" | "stale";
  deletable?: boolean;
  delete_block_reason?: string | null;
  head_seq: number;
  lifecycle_seq?: number;
  request_ids: string[];
};
export type BrokerSources = {
  reporting_month_id: number;
  items: BrokerSource[];
  confirmation_count: number;
  status: "empty" | "ok" | "needs_confirmation";
  severity: "warning" | null;
  financial_effects: 0;
};
export type BrokerSourceResult = {
  index: number;
  item: BrokerSource | null;
  duplicate?: boolean;
  error: { code: string; message: string } | null;
};
export type BrokerXmlAutoPhaseOutcome =
  | "skipped"
  | "needs_review"
  | "unconfirmed"
  | "not_started"
  | (string & {});
export type BrokerXmlAutoProcessResult = {
  source: BrokerSource;
  base: {
    request_id: string;
    reporting_month_id: number;
    account_id: number;
    confirmation_digest: string;
    status: "draft" | "closed";
    import_id: number;
    exceptions: string[];
    accepted: {
      document: { document_sha256: string } | null;
      position_ids: number[];
      trade_ids: number[];
      cash_id: number;
      source_digest: string;
      projection_digest: string;
      cash_reconciliation?: { statement_amount: string };
    };
  } | null;
  statement_evidence: BrokerXmlAutoPhaseOutcome;
  money: BrokerXmlAutoPhaseOutcome;
  status: "processed" | "partial" | "unconfirmed";
  reason_code: string | null;
  summary: string;
  details: string[];
  unconfirmed_phase: string | null;
  statement_needs_review: boolean;
  account_id?: number;
  account_name?: string | null;
  positions_count?: number;
  trades_count?: number;
  ending_cash?: string | null;
  payout_count?: number | null;
  accepted_aliases?: { identity: string; account_id: number }[];
  has_standalone_money?: boolean | null;
  accepted_money_ordinals?: number[];
  receipts?: {
    base_request_id: string | null;
    statement_request_id: string | null;
    money_request_id: string | null;
  };
};
export const readBrokerSources = (monthId: number, signal?: AbortSignal) =>
  apiRequest<BrokerSources>(`/api/months/${monthId}/broker-sources`, { signal });
export function autoProcessBrokerXmlSource(monthId: number, intakeId: number, file: File) {
  const form = new FormData();
  form.append("file", file);
  return apiMultipart<BrokerXmlAutoProcessResult>(
    `/api/months/${monthId}/broker-sources/xml/${intakeId}/auto-process`,
    form,
  );
}
export const linkBrokerSourceInstrument = (
  monthId: number,
  payload: { intake_id: number; ordinal: number; reg_number: string; instrument_id: number },
) =>
  apiRequest<BrokerSources & { linked: { reg_number: string; isin: string } }>(
    `/api/months/${monthId}/broker-sources/instrument-link`,
    { method: "POST", body: payload },
  );
export const deleteInvestmentProof = (monthId: number, sha256: string) =>
  apiRequest<{ retired_proofs: number; financial_effects: 0 }>(
    `/api/months/${monthId}/broker-sources/investment/${encodeURIComponent(sha256)}`,
    { method: "DELETE" },
  );
export const deleteBrokerSourceFile = (monthId: number, item: BrokerSource) => {
  const xmlParams = new URLSearchParams();
  if (item.head_seq != null) xmlParams.set("expected_head_seq", String(item.head_seq));
  if (item.lifecycle_seq != null)
    xmlParams.set("expected_lifecycle_seq", String(item.lifecycle_seq));
  const xmlQuery = xmlParams.toString();
  const path =
    item.kind === "mybroker_xml"
      ? `/api/months/${monthId}/broker-sources/xml/${item.intake_id}${xmlQuery ? `?${xmlQuery}` : ""}`
      : item.kind === "income_pdf"
        ? `/api/months/${monthId}/broker-sources/income/${encodeURIComponent(item.document_sha256)}`
        : `/api/months/${monthId}/broker-sources/investment/${encodeURIComponent(item.document_sha256)}`;
  return apiRequest<{ retired_files?: number; retired_proofs?: number; financial_effects: number }>(
    path,
    { method: "DELETE" },
  );
};
export const saveInvestmentProofDisplayName = (
  monthId: number,
  sha256: string,
  displayFilename: string,
) =>
  apiRequest<{ saved_proofs: number; financial_effects: 0 }>(
    `/api/months/${monthId}/broker-sources/investment/${encodeURIComponent(sha256)}/display-name`,
    { method: "POST", body: { display_filename: displayFilename } },
  );
export const declineSourceMoneyOperation = (intakeId: number, reference: string) =>
  apiRequest<{
    intake_id: number;
    source_reference: string;
    classification: "unknown";
    status: "confirmed";
  }>(`/api/source-intakes/${intakeId}/money-classifications/${encodeURIComponent(reference)}`, {
    method: "PUT",
    body: { classification: "unknown" },
  });
export function uploadBrokerSources(monthId: number, files: File[], requestId: string) {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  form.append("request_id", requestId);
  return apiMultipart<BrokerSources & { results: BrokerSourceResult[] }>(
    `/api/months/${monthId}/broker-sources`,
    form,
  );
}

export async function brokerFileIdentity(file: File) {
  const bytes = await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(file);
  });
  const sha = async (value: BufferSource) =>
    [...new Uint8Array(await crypto.subtle.digest("SHA-256", value))]
      .map((v) => v.toString(16).padStart(2, "0"))
      .join("");
  const name = JSON.stringify(file.name).replace(
    /[\u007f-\uffff]/g,
    (character) => `\\u${character.charCodeAt(0).toString(16).padStart(4, "0")}`,
  );
  return {
    document_sha256: await sha(bytes),
    filename_digest: await sha(new TextEncoder().encode(name)),
  };
}
