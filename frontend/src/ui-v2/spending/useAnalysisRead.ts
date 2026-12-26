import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { readAnalysis } from "../../api/diaryAnalysis";
import { spendingApi } from "../../api/spending";
import { currentMonth, validMonth } from "./common";

export function useAnalysisRead() {
  const [params] = useSearchParams();
  const month = params.get("month") ?? currentMonth();
  const previous = params.get("previous");
  const invalid =
    !validMonth(month) ||
    params.getAll("month").length > 1 ||
    params.getAll("previous").length > 1 ||
    (previous !== null && !validMonth(previous));
  const category = params.get("category");
  const query = useQuery({
    queryKey: ["spending", "analysis", month, previous],
    queryFn: async ({ signal }) => {
      const data = await readAnalysis(month, previous, signal);
      if (data.month !== month || (previous !== null && data.comparison.previous !== previous))
        throw new Error("Mismatched diary analysis");
      return data;
    },
    enabled: !invalid,
    // Payments, imports and the report itself can change on other pages.
    refetchOnMount: "always",
    gcTime: 0,
  });
  const source = useQuery({
    queryKey: ["spending", "month", month],
    queryFn: ({ signal }) => spendingApi.month(month, signal),
    enabled: !invalid && category !== null,
  });
  return { month, previous, invalid, category, query, source };
}
