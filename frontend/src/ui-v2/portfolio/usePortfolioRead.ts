import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import {
  investmentResultsQuery,
  type InvestmentAssetClass,
  type InvestmentMonths,
} from "../../api/investmentResults";
import { incomeMonths } from "../incomeQueries";
import { sortReportingMonths } from "../monthSelection";
import { classNames } from "./investmentPresentation";
import { selectedReport } from "./PortfolioTitle";

export const periods: InvestmentMonths[] = [1, 3, 12];

/** Start the first two reads while the route is still loading its presentation. */
export function usePortfolioRead() {
  const [params] = useSearchParams();
  const query = useQuery(incomeMonths);
  const reports = sortReportingMonths(query.data ?? []);
  const month = selectedReport(reports, params);
  const months = periods.find((value) => String(value) === (params.get("months") ?? "12"));
  const account = params.get("account") ?? "";
  const kind = params.get("asset_class");
  const asset = (Object.keys(classNames) as InvestmentAssetClass[]).find((value) => value === kind);
  const invalid =
    !months ||
    (kind != null && !asset) ||
    ["account", "asset_class", "months", "instrument", "view"].some(
      (key) => params.getAll(key).length > 1,
    );
  const options = investmentResultsQuery({
    reportingMonthId: month?.id ?? 0,
    months: months === 3 ? [3] : [1, 12],
  });
  const calendar = params.get("statement_year") === "1";
  const unfiltered = useQuery({
    ...options,
    subscribed: !calendar,
    enabled: !calendar && !!month && !invalid && !query.isError,
  });
  return {
    query,
    reports,
    month,
    months,
    account,
    asset,
    invalid,
    unfiltered,
    key: options.queryKey,
  };
}
