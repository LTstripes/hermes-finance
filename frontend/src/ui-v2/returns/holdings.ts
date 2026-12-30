import { queryOptions } from "@tanstack/react-query";
import { readInvestmentPart } from "../../api/investmentBatch";
import { investmentResultsKey } from "../../api/investmentResults";
import type { InstrumentMetric } from "../../api/sourceReturns";
import type { PositionRate } from "./cards";
import type { Metric } from "./model";

export type HoldingInstrument = {
  isin: string;
  accounts: {
    scope: string;
    canonical_account_id: number | null;
    valuation_date: string | null;
    current_value: Metric;
    xirr: PositionRate;
  }[];
  aggregate: { current_value: InstrumentMetric<string> };
};

export type InvestmentHoldings = {
  contract_version: "investment_holdings_v1";
  instruments: HoldingInstrument[];
};

// Native histories are independent of the selected result period and account filters.
export const holdingsQuery = queryOptions({
  queryKey: [...investmentResultsKey, "holdings"],
  queryFn: async ({ client, signal }) => {
    const data = await readInvestmentPart<InvestmentHoldings>(
      client,
      "holdings",
      "/api/returns/investment-results/holdings",
      signal,
    );
    if (data?.contract_version !== "investment_holdings_v1" || !Array.isArray(data.instruments))
      throw new Error("Investment holdings contract mismatch");
    return data;
  },
  staleTime: 5 * 60 * 1000,
});
