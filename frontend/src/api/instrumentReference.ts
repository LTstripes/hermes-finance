import { apiRequest } from "./client";

export type InstrumentReferenceEvent = {
  kind: "CPN" | "CALL" | "MTY" | "CONV";
  key: string;
  data: Record<string, unknown>;
  field_freshness: Record<string, string>;
  preserved_omitted_fields: string[];
  previous_changed_content: Record<string, unknown>;
  last_seen_at: string | null;
  last_confirmed_at: string;
  observed_in_latest_attempt: boolean;
};

export type InstrumentReferenceCard = {
  instrument: { isin: string | null; name: string; instrument_type: string };
  mapping: {
    state: "mapped" | "unmapped" | "excluded";
    provider: string | null;
    provider_instrument_id: string | null;
  };
  status: "current" | "partial" | "failed" | "refreshing" | "unavailable";
  identity_status: "current" | "mismatch" | "unavailable";
  last_checked_at: string | null;
  last_success_at: string | null;
  last_changed_at: string | null;
  source_as_of: string | null;
  data: Record<string, unknown>;
  previous_changed_content: Record<string, unknown>;
  groups: Record<string, Record<string, unknown>>;
  field_freshness: Record<string, string>;
  coverage: Record<string, unknown>;
  reason_codes: string[];
  events: InstrumentReferenceEvent[];
};

export type InstrumentReferenceCandidate = {
  provider_instrument_id: string;
  isin: string;
  name?: string | null;
  ticker?: string | null;
  instrument_type?: string | null;
  class_code?: string | null;
};

export type InstrumentReferenceBatchResult = {
  isin: string;
  status: string;
  reason_code?: string;
  reason_codes?: string[];
};

export function getInstrumentReference(isin: string, signal?: AbortSignal) {
  return apiRequest<InstrumentReferenceCard>(
    `/api/instruments/reference/by-isin/${encodeURIComponent(isin)}`,
    { signal },
  );
}

export function refreshInstrumentReference(isin: string) {
  return apiRequest<InstrumentReferenceCard>(
    `/api/instruments/reference/by-isin/${encodeURIComponent(isin)}/refresh`,
    { method: "POST" },
  );
}

export function discoverInstrumentReference(isin: string) {
  return apiRequest<{ candidates: InstrumentReferenceCandidate[] }>(
    `/api/instruments/reference/by-isin/${encodeURIComponent(isin)}/discover`,
    { method: "POST" },
  );
}

export function confirmInstrumentReferenceMapping(isin: string, providerInstrumentId: string) {
  return apiRequest<InstrumentReferenceCard>(
    `/api/instruments/reference/by-isin/${encodeURIComponent(isin)}/mapping`,
    { method: "PUT", body: { provider_instrument_id: providerInstrumentId } },
  );
}

export function refreshInstrumentReferenceBatch(isins: string[]) {
  return apiRequest<{ results: InstrumentReferenceBatchResult[] }>(
    "/api/instruments/reference/batch",
    { method: "POST", body: { isins } },
  );
}
