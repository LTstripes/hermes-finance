import type {
  InvestmentAmount,
  InvestmentAssetClass,
  InvestmentPosition,
  InvestmentTotals,
  InvestmentWindow,
} from "../../api/investmentResults";
import type { ReportingMonth } from "../../api/types";
import { formatMonth } from "../../lib/format";
import type { HoldingRow } from "../capitalHoldings";
import { displayMetric, displayWhole, unavailable } from "../returns/model";

export const classNames: Record<InvestmentAssetClass, string> = {
  stock: "Акции",
  bond: "Облигации",
  deposit: "Вклады",
  gold: "Золото",
  other: "Прочее",
};
export const colors: Record<InvestmentAssetClass, string> = {
  stock: "var(--c-stock)",
  bond: "var(--c-bond)",
  deposit: "var(--c-dep)",
  gold: "var(--c-gold)",
  other: "var(--muted)",
};
export function periodName(month: ReportingMonth, count: number) {
  return count === 1 ? formatMonth(month.year, month.month).split(/\s+/)[0] : `${count} мес.`;
}
export function kopecks(value: string | null | undefined, signed = true, exact = false) {
  const metric = { ...unavailable, value: value ?? null };
  return (exact ? displayMetric : displayWhole)(metric, signed);
}
export function amountText(amount?: InvestmentAmount, signed = true, exact = false) {
  if (amount?.known_kopecks == null) return "—";
  return (amount.estimate ? "≈ " : "") + kopecks(amount.known_kopecks, signed, exact);
}
export function amountNote(amount?: InvestmentAmount) {
  const notes = [];
  if (amount?.coverage === "partial") notes.push("известная часть");
  if (amount?.estimate) notes.push("оценка");
  return notes.join(" · ");
}
export function resultLabel(totals: InvestmentTotals, full = "Результат за период") {
  if (totals.result.known_kopecks === null) return full;
  if (totals.price_change.known_kopecks === null)
    return totals.price_change.coverage === "not_applicable"
      ? "Проценты по вкладам"
      : "Выплаты за доступные даты";
  return totals.result.coverage === "partial" ? "Часть результата" : full;
}
export function resultHref(id: number, months: number, extra: Record<string, string> = {}) {
  return `/v2/returns?${new URLSearchParams({ view: "results", month: String(id), months: String(months), ...extra })}`;
}
/** No name, amount, or catalogue-only guesses. A deposit is a single dated placement. */
export function holdingMatch(row: HoldingRow, position: InvestmentPosition) {
  if (row.kind === "cash" || row.accountId == null || row.accountId !== position.account_id)
    return false;
  if (row.kind === "deposit")
    return position.asset_class === "deposit" && row.key === `deposit-${position.snapshot_id}`;
  return (
    position.asset_class !== "deposit" &&
    row.instrumentId != null &&
    row.instrumentId === position.instrument_id &&
    (position.snapshot_id == null || row.key === `position-${position.snapshot_id}`) &&
    (row.isin == null || row.isin === position.isin)
  );
}
export function instrumentFor(position: InvestmentPosition, window: InvestmentWindow) {
  return window.instruments?.find((group) => group.position_ids.includes(position.id));
}
