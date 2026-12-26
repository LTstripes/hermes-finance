import { apiRequest } from "./client";
import type { CashFlowLadder } from "./types";

export function getCashFlowLadder(
  monthId: number,
  signal?: AbortSignal,
  current = false,
  fromDate?: string,
  forecastVersion = "v1",
): Promise<CashFlowLadder> {
  const params = new URLSearchParams({ forecast_version: forecastVersion });
  if (current) params.set("current", "true");
  if (fromDate) params.set("from_date", fromDate);
  return apiRequest<CashFlowLadder>(
    `/api/months/${monthId}/cash-flow-ladder?${params.toString()}`,
    { method: "GET", signal },
  );
}
