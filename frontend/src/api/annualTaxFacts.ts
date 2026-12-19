import { apiRequest } from "./client";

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
export type AnnualReport = {
  account_id: number;
  account_name: string;
  account_type: string;
  tax_year: number;
  scope: string;
  rows: Comparison[];
  payments: Record<string, string>;
  withdrawn: FactVersion[][];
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
