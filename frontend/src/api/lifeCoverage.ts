import { apiRequest } from "./client";

interface Figures {
  passive: string;
  expenses: string;
  ordinary: string;
  expenses_pct: string | null;
  ordinary_pct: string | null;
}

export interface CoverageHistory {
  latest_closed_report_id: number | null;
  history_start: string | null;
  months: (Figures & { month: string; accounts: number })[];
  excluded: { month: string; reasons: string[] }[];
  scope_changed: boolean;
  peak: { month: string; share: string } | null;
  totals:
    | (Figures & {
        unknown: string;
        remaining: string;
        impact: string;
        remaining_pct: string | null;
      })
    | null;
  groups: { month: string; category: string; amount: string }[];
}

export function getLifeCoverage(signal: AbortSignal) {
  return apiRequest<CoverageHistory>("/api/spending/life-coverage", { method: "GET", signal });
}
