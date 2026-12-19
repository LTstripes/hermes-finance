import { apiRequest } from "./client";

export type RegistrationMapping = {
  id: number;
  reg_number: string;
  isin: string;
  note: string | null;
  updated_at: string;
  instrument_id: number | null;
  instrument_name: string | null;
};

export type RegistrationPreview = {
  current: RegistrationMapping;
  target: { instrument_id: number; instrument_name: string; isin: string };
  reference_conflict: boolean;
  drafts: {
    id: number;
    date: string;
    amount_kopecks: string;
    currency: string;
    classification: "coupon" | "dividend";
    instrument_name: string | null;
    will_link: boolean;
  }[];
  preview_token: string;
};

type Correction = {
  reg_number: string;
  expected_isin: string;
  expected_updated_at: string;
  instrument_id: number;
  isin: string;
};

const path = "/api/security-reg-isin-mappings";

export async function listRegistrationMappings(signal?: AbortSignal) {
  const { mappings } = await apiRequest<{ mappings: RegistrationMapping[] }>(path, {
    method: "GET",
    signal,
    cache: "no-store",
  });
  return mappings;
}

export function previewRegistrationMapping(id: number, body: Correction) {
  return apiRequest<RegistrationPreview>(`${path}/${id}/preview`, { method: "POST", body });
}

export function saveRegistrationMapping(id: number, body: Correction & { preview_token: string }) {
  return apiRequest<{ mapping: RegistrationMapping; changed: number }>(`${path}/${id}`, {
    method: "PUT",
    body,
  });
}
