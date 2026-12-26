import type { CategoryAmount, SpendingComparison, SpendingMonth } from "../api/spending";
import { toKopecks } from "../lib/money";
import { spendingComparisonNote } from "./uiV2Copy";

// The server uses the unrounded mean. A fraction of a kopeck can display as zero.
export function comparisonPercent(row: SpendingComparison | CategoryAmount) {
  const average = "average_total" in row ? row.average_total : row.average_3m;
  return average && toKopecks(average.amount) !== 0n ? row.delta_percent : null;
}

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
    sample.unsettled && "В прошлых месяцах остались операции в обработке или на проверке.",
    spendingComparisonNote(data.has_manual, sample.months),
  ]
    .filter(Boolean)
    .join(" ");
}

export function comparisonFor(
  data: SpendingMonth,
  sample: SpendingComparison | null = data.comparison?.same_accounts ?? data.comparison,
) {
  if (
    !data.total ||
    data.partial ||
    !data.has_statement ||
    !data.coverage.full ||
    data.processing_count ||
    data.open_exceptions.count
  )
    return null;
  return sample?.months.length && sample.category_changes !== null && !comparisonNote(data, sample)
    ? sample
    : null;
}
