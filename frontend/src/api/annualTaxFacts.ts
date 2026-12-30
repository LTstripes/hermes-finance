import { apiMultipart, apiRequest } from "./client";

export type TaxDocument = {
  source: string;
  document_type: string;
  line: string;
  kind: "benefit" | "contribution" | "withheld" | "refund";
  coverage: "annual" | "partial" | "payment";
  start: string;
  end: string;
  currency: "RUB";
  amount: string | null;
  status: string | null;
  payment: string | null;
  payment_date: string | null;
  withdrawn: boolean;
};
export type FactVersion = { id: number; document: TaxDocument };
export type Comparison = {
  field: TaxDocument["kind"] | "gross" | "net";
  origin: string | null;
  detail: string;
  document: string | null;
  record: string | null;
  reference: string;
  state: "match" | "different" | "missing" | "incomparable";
  reason: string;
  history: FactVersion[];
};
export type AnnualCheck = Pick<Comparison, "document" | "record" | "state" | "reason"> & {
  scope: "agent" | "account";
  code: string;
  label: string;
  source: string;
  target: string;
};
type DocumentValues = { label: string; value: string }[];
export type AnnualDocument = {
  id: number;
  format: "alfa_xml" | "alfa_pdf" | "alfa_archive";
  scope: "account" | "agent";
  notice: string;
  issued_on: string | null;
  year: number;
  values: DocumentValues;
  versions: number;
  history?: { id: number; values: DocumentValues; withdrawn: boolean }[];
};
export type AnnualPreview = {
  document: AnnualDocument;
  previous_id: number | null;
  token: string;
  duplicate: boolean;
  notice: string;
};
export type AnnualReport = {
  account_id: number;
  account_name: string;
  account_type: string;
  tax_year: number;
  scope: string;
  rows: Comparison[];
  payments: Record<string, string>;
  withdrawn: FactVersion[][];
  annual?: { checks: AnnualCheck[]; documents: AnnualDocument[] };
};

const path = "/api/annual-tax-facts";
export async function annualReport(account: number, year: number, signal?: AbortSignal) {
  const report = await apiRequest<AnnualReport>(`${path}?account_id=${account}&tax_year=${year}`, {
    method: "GET",
    signal,
  });
  if (report.account_id !== account || report.tax_year !== year)
    throw new Error("Получены данные другого счёта или года.");
  return report;
}

export function saveDocument(
  { account_id, tax_year, scope }: AnnualReport,
  document: TaxDocument,
  previous_id?: number,
) {
  return apiRequest<{ id: number }>(path, {
    method: "POST",
    body: { account_id, tax_year, scope, document, previous_id },
  });
}

function documentForm({ account_id, tax_year, scope }: AnnualReport, file: File) {
  const form = new FormData();
  form.set("file", file);
  form.set("account_id", String(account_id));
  form.set("tax_year", String(tax_year));
  form.set("scope", scope);
  return form;
}

export function previewAnnual(report: AnnualReport, file: File, signal: AbortSignal) {
  return apiMultipart<AnnualPreview>(`${path}/preview`, documentForm(report, file), signal);
}

export function confirmAnnual(report: AnnualReport, file: File, token: string) {
  const form = documentForm(report, file);
  form.set("token", token);
  return apiMultipart<{ id: number }>(`${path}/confirm`, form);
}

export function withdrawAnnual({ account_id, tax_year, scope }: AnnualReport, previous_id: number) {
  return apiRequest<{ id: number }>(`${path}/withdraw`, {
    method: "POST",
    body: { account_id, tax_year, scope, previous_id },
  });
}
