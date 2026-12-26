import type { InvestmentResults } from "../../api/investmentResults";
import type { CapitalChangeComponent, MoneyValue, ReportingMonth } from "../../api/types";
import { fromKopecks, rub, toKopecks } from "../../lib/money";

export type ClassPrice = {
  key: "stock" | "bond";
  label: string;
  amount: MoneyValue;
};

/** Only partition an existing, exact market step. Never derive it from balances. */
export function capitalClassPrices(
  month: ReportingMonth,
  market: CapitalChangeComponent,
  results?: InvestmentResults,
) {
  if (
    !results ||
    results.reporting_month_id !== month.id ||
    results.snapshot_date !== month.snapshot_date
  )
    return null;
  const window = results.windows.find((row) => row.months === 1);
  if (!window?.positions || !window.instruments || window.period.end !== month.snapshot_date)
    return null;
  const first = new Date(`${month.snapshot_date.slice(0, 7)}-01T00:00:00Z`);
  if (Number.isNaN(first.getTime())) return null;
  first.setUTCDate(0);
  if (first.toISOString().slice(0, 10) !== window.period.start) return null;

  const accounts = new Map(market.items.map((row) => [row.account_id, row]));
  if (!accounts.size || accounts.size !== market.items.length) return null;
  const archive = new Set(
    window.instruments.filter((row) => row.archived).flatMap((row) => row.position_ids),
  );
  const prices = new Map<ClassPrice["key"], bigint>();
  const byAccount = new Map<number, bigint>();
  let partial =
    window.missing_closed_months.length > 0 ||
    window.reason_codes.includes("month_instrument_results_unavailable");
  const seen = new Set<string>();
  for (const row of window.positions) {
    if (row.method !== "clean_instrument_return_v1") continue;
    if (row.account_id === null) {
      partial = true;
      continue;
    }
    if (!accounts.has(row.account_id) || archive.has(row.id)) continue;
    if (seen.has(row.id)) return null;
    seen.add(row.id);
    const price = row.totals.price_change;
    const kind = row.asset_class;
    if (
      (kind !== "stock" && kind !== "bond") ||
      row.period?.start !== window.period.start ||
      row.period.end !== window.period.end ||
      price.known_kopecks === null ||
      price.coverage !== "complete" ||
      price.estimate
    ) {
      partial = true;
      continue;
    }
    const value = BigInt(price.known_kopecks);
    prices.set(kind, (prices.get(kind) ?? 0n) + value);
    byAccount.set(row.account_id, (byAccount.get(row.account_id) ?? 0n) + value);
  }
  if (!prices.size) return null;
  if (byAccount.size !== accounts.size) partial = true;
  const parts: ClassPrice[] = [];
  for (const key of ["stock", "bond"] as const) {
    const value = prices.get(key);
    if (value !== undefined)
      parts.push({
        key,
        label: key === "stock" ? "Акции" : "Облигации",
        amount: rub(fromKopecks(value)),
      });
  }
  const total = [...prices.values()].reduce((sum, value) => sum + value, 0n);
  const split =
    !partial &&
    market.amount !== null &&
    !market.reason_codes.length &&
    market.items.every(
      ({ account_id, amount, reason_codes }) =>
        amount !== null &&
        !reason_codes.length &&
        byAccount.get(account_id) === toKopecks(amount.amount),
    ) &&
    total === toKopecks(market.amount.amount) &&
    total === toKopecks(market.known_subtotal.amount);
  return { parts, split, partial };
}
