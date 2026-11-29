import type { PortfolioSourceCoverage } from "../api/types";

export function capitalUnavailable(coverage?: PortfolioSourceCoverage | null): boolean {
  return (
    coverage?.status === "unavailable" ||
    coverage?.reason_codes.includes("future_dated_valuation") === true
  );
}
