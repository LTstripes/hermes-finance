import { useCallback } from "react";
import { useSearchParams } from "react-router";

import { GoalsWorkspace } from "./GoalsWorkspace";

function parseMonthId(value: string): number | null {
  if (!/^\d+$/.test(value)) return null;
  const monthId = Number(value);
  return Number.isSafeInteger(monthId) && monthId > 0 ? monthId : null;
}

export default function UiV2GoalsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const goalValues = searchParams.getAll("goal");
  const monthValues = searchParams.getAll("month");
  const rawMonth = monthValues[0];
  const monthContext =
    rawMonth === undefined ? undefined : monthValues.length === 1 ? parseMonthId(rawMonth) : null;
  const monthContextError =
    monthValues.length > 1 || (rawMonth !== undefined && monthContext === null)
      ? "В ссылке указан некорректный месяц. Выбери доступный отчётный месяц."
      : null;
  const returnQuery = searchParams.toString();
  const incomeReturnTo = `/v2/income${returnQuery ? `?${returnQuery}` : ""}`;

  const updateMonthContext = useCallback(
    (monthId: number, options?: { replace?: boolean }) => {
      const next = new URLSearchParams(searchParams);
      next.set("month", String(monthId));
      if (options?.replace) setSearchParams(next, { replace: true });
      else setSearchParams(next);
    },
    [searchParams, setSearchParams],
  );

  return (
    <GoalsWorkspace
      incomeReturnTo={incomeReturnTo}
      goalContext={
        goalValues.length === 0
          ? undefined
          : goalValues.length === 1
            ? parseMonthId(goalValues[0])
            : null
      }
      onGoalChange={(id) => {
        const next = new URLSearchParams(searchParams);
        next.set("goal", String(id));
        setSearchParams(next);
      }}
      monthContext={monthContext}
      monthContextError={monthContextError}
      onMonthContextChange={updateMonthContext}
      presentation="v2"
    />
  );
}
