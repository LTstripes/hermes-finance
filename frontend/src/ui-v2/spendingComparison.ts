import type { SpendingComparison, SpendingMonth } from "../api/spending";
import { spendingComparisonNote } from "./uiV2Copy";

export function comparisonNote(data: SpendingMonth, sample: SpendingComparison) {
  const accounts = sample.months.some((m) => !m.same_accounts);
  const entries = data.included_sources.includes("expense_entries");
  const differentEntries = sample.months.some(
    (m) => m.included_sources.includes("expense_entries") !== entries,
  );
  return [
    accounts &&
      (data.has_statement
        ? "Состав счетов в выписках различается."
        : "В этом месяце нет банковской выписки."),
    differentEntries && "Записи отчёта входят не во все итоги.",
    spendingComparisonNote(data.has_manual, sample.months),
  ]
    .filter(Boolean)
    .join(" ");
}

export function comparisonFor(data: SpendingMonth) {
  if (
    !data.total ||
    data.partial ||
    !data.has_statement ||
    !data.coverage.full ||
    data.processing_count ||
    data.open_exceptions.count
  )
    return null;
  const sample = data.comparison?.same_accounts ?? data.comparison;
  return sample && !comparisonNote(data, sample) ? sample : null;
}
