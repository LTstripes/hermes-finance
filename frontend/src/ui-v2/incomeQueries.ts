import { queryOptions, skipToken } from "@tanstack/react-query";
import { listMonths } from "../api/months";
import { getIncomePlanOverview } from "../api/summary";
import { getTotalIncome } from "../api/totalIncome";
import { queryKeys } from "../queryClient";

export const incomeMonths = queryOptions({
  queryKey: queryKeys.months,
  queryFn: ({ signal }) => listMonths(signal),
});

export function incomeOverview(monthId: number | null) {
  return queryOptions({
    queryKey: queryKeys.incomePlanOverview(monthId),
    queryFn: monthId === null ? skipToken : ({ signal }) => getIncomePlanOverview(monthId, signal),
  });
}

export function incomeTotal(monthId: number | null) {
  return queryOptions({
    queryKey: queryKeys.totalIncome(monthId),
    queryFn: monthId === null ? skipToken : ({ signal }) => getTotalIncome(monthId, signal),
  });
}
