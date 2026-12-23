import { addThreshold } from "../lib/bondThreshold";
import type { BenchmarkExport } from "./benchmark";
import { type ApiDownload, apiDownload, apiRequest } from "./client";

export function getSpendingReviewPeriod(signal?: AbortSignal) {
  return apiRequest<{ first: string | null; last: string | null; months: number }>(
    "/api/export/ai-spending-review/period",
    { signal, cache: "no-store" },
  );
}

export function downloadMarkdownReport(
  monthId: number,
  signal?: AbortSignal,
): Promise<ApiDownload> {
  return apiDownload(`/api/months/${monthId}/export/markdown`, {
    method: "POST",
    signal,
  });
}

export function downloadJsonReport(monthId: number, signal?: AbortSignal): Promise<ApiDownload> {
  return apiDownload(`/api/months/${monthId}/export/json`, {
    method: "POST",
    signal,
  });
}

export function downloadAiAnalysisBundleJson(signal?: AbortSignal): Promise<ApiDownload> {
  return apiDownload("/api/export/ai-analysis-bundle", {
    method: "POST",
    signal,
  });
}

export function downloadAiAnalysisBundleMarkdown(signal?: AbortSignal): Promise<ApiDownload> {
  return apiDownload("/api/export/ai-analysis-bundle/markdown", {
    method: "POST",
    signal,
  });
}

export function downloadAiFinancialReviewJson(
  includePurchases = false,
  signal?: AbortSignal,
  comparison?: BenchmarkExport,
  detailedReference = false,
): Promise<ApiDownload> {
  const params = new URLSearchParams();
  if (includePurchases) params.set("include_purchases", "true");
  if (detailedReference) params.set("detailed_reference", "true");
  addThreshold(params);
  const query = params.size ? `?${params}` : "";
  return apiDownload(`/api/export/ai-financial-review/json${query}`, {
    method: comparison ? "POST" : "GET",
    body: comparison,
    signal,
  });
}

export function downloadAiReviewsZip(
  includePurchases = false,
  signal?: AbortSignal,
  comparison?: BenchmarkExport,
  detailedReference = false,
  overview = false,
): Promise<ApiDownload> {
  const params = new URLSearchParams();
  if (overview) params.set("overview", "true");
  if (includePurchases && !overview) params.set("include_purchases", "true");
  if (detailedReference && !overview) params.set("detailed_reference", "true");
  addThreshold(params);
  const query = params.size ? `?${params}` : "";
  return apiDownload(`/api/export/ai-reviews/zip${query}`, {
    method: comparison ? "POST" : "GET",
    body: comparison,
    signal,
  });
}

export function downloadAiSpendingReviewJson(signal?: AbortSignal): Promise<ApiDownload> {
  return apiDownload("/api/export/ai-spending-review/json", { method: "GET", signal });
}
