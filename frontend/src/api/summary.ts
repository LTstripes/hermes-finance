import { ApiClientError, apiRequest } from "./client";
import type { CashFlowLadder, IncomePlanSummary, MonthSummary, MoneyValue } from "./types";

const UNAVAILABLE_MONEY: MoneyValue = { amount: "", currency: "RUB" };

/**
 * Load the month summary used by the editor.
 *
 * Incomplete salary-tax history is an expected backfill state: it must make
 * calculated tax unavailable, not make the whole month editor unavailable.
 * Other API errors still fail normally.
 */
export async function getMonthSummary(
  monthId: number,
  signal?: AbortSignal,
  includeCapitalChange = true,
): Promise<MonthSummary> {
  try {
    return await apiRequest<MonthSummary>(
      `/api/months/${monthId}/summary${includeCapitalChange ? "" : "?include_capital_change=false"}`,
      {
        method: "GET",
        signal,
      },
    );
  } catch (error) {
    if (error instanceof ApiClientError && error.code === "salary_tax_history_incomplete") {
      return {
        month: {
          id: monthId,
          year: 0,
          month: 0,
          status: "draft",
          snapshot_date: "",
          source: "manual",
        },
        salary_tax: {
          tax: UNAVAILABLE_MONEY,
          calculated_net: UNAVAILABLE_MONEY,
        },
        salary_actual_net: UNAVAILABLE_MONEY,
      };
    }
    throw error;
  }
}

/** Read-only summary slice used by the UI v2 Income and plans section. */
export function getIncomePlanSummary(
  monthId: number,
  signal?: AbortSignal,
  current = false,
): Promise<IncomePlanSummary> {
  const params = new URLSearchParams({ forecast_version: "v1" });
  if (current) params.set("current", "true");
  return apiRequest<IncomePlanSummary>(
    `/api/months/${monthId}/income-plan-summary?${params.toString()}`,
    {
      method: "GET",
      signal,
    },
  );
}

/** Shared calendar and planning summary from one database snapshot. */
export function getIncomePlanOverview(monthId: number, signal?: AbortSignal, fromDate?: string) {
  const params = new URLSearchParams({ forecast_version: "v1" });
  if (fromDate) params.set("from_date", fromDate);
  return apiRequest<{ summary: IncomePlanSummary; ladder: CashFlowLadder }>(
    `/api/months/${monthId}/income-plan-overview?${params}`,
    { signal },
  );
}
