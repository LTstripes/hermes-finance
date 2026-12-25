import { Segmented } from "./SelectionIndicator";
import { useState } from "react";
import type { ClosedReportComparison } from "../api/types";

type Diary = ClosedReportComparison["spending_context"];

/** These are alternative explanations of the same closed balance, never a write. */
export function useDiaryBasis(diary: Diary) {
  const [selectedMonth, select] = useState<string | null>(null);
  if (
    !diary ||
    diary.status !== "available" ||
    !diary.expense_delta ||
    !diary.adjusted_unexplained ||
    !diary.adjusted_personal_savings ||
    !diary.adjusted_monthly_flow
  )
    return { controls: null, adjusted: null };
  const active = selectedMonth === diary.month;
  const controls = (
    <Segmented aria-label="Расходы для объяснения капитала">
      <button type="button" aria-pressed={!active} onClick={() => select(null)}>
        По отчёту
      </button>
      <button type="button" aria-pressed={active} onClick={() => select(diary.month)}>
        С дневником
      </button>
    </Segmented>
  );
  return { controls, adjusted: active ? diary : null };
}
