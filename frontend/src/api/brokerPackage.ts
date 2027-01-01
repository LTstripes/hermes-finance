import { apiMultipart } from "./client";

export interface PackageAccount {
  intake_id: number;
  source_account: string;
  account_id: number;
  account_name: string;
  base_accepted: boolean;
  positions: number;
  position_checks?: {
    isin: string;
    xml_quantity: string | null;
    pdf_quantity: string | null;
    xml_kopecks: string | null;
    pdf_kopecks: string | null;
    mismatch: boolean;
  }[];
  closing_cash_kopecks: string;
  trades: number;
  prior_trades: number;
  pending_trades: number;
  settlement_count: number;
  settlement_kopecks: string;
  fee_count: number;
  fee_kopecks: string;
  statement: "not_required" | "pending" | "accepted";
  sections: ("4_Transfers" | "5_UFSR" | "source_bookkeeping")[];
  exceptions: string[];
  forecast_as_of: string | null;
  return_status: "not_saved" | "stale" | "unavailable" | "partial" | "provisional";
  payouts: {
    ordinal: number;
    instrument_name: string;
    kind: "coupon" | "dividend";
    isin: string;
    registration: string;
    net_kopecks: string;
    date: string;
    planned_dates: string[];
    status: "pending" | "accepted" | "declined";
  }[];
}

export interface PackageReview {
  reporting_month_id: number;
  start: string;
  end: string;
  accounts: PackageAccount[];
  pdf_payout_count: number;
  mappings: { reg_number: string; isin: string }[];
  pending_count: number;
  pending_net_kopecks: string;
  accepted_count: number;
  phase: "bases" | "review" | "done";
  preview_token: string;
}

export function brokerPackage(
  monthId: number,
  xml: File[],
  pdf: File,
  review?: PackageReview,
  links = false,
) {
  const form = new FormData();
  for (const file of xml) form.append("xml", file);
  form.append("pdf", pdf);
  if (review) {
    form.append("phase", review.phase);
    form.append("token", review.preview_token);
    form.append("confirmed", "yes");
    form.append("links", links ? "yes" : "no");
  }
  return apiMultipart<PackageReview>(
    `/api/months/${monthId}/broker-sources/package-${review ? "apply" : "preview"}`,
    form,
  );
}
