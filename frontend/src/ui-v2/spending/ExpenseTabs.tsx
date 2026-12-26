import { Link, useLocation, useSearchParams } from "react-router";
import { Button } from "../../components/ui";
import { ReportHeader } from "../ReportMonthSelect";
import { UiV2Tabs } from "../UiV2Tabs";
import {
  currentMonth,
  importPath,
  MonthSelect,
  shiftMonth,
  spendingPath,
  validMonth,
} from "./common";
import styles from "./Spending.module.css";

export const analysisPath = `${spendingPath}/analysis`;

// A calendar key belongs to the diary. Never forward it as a numeric reporting-month id.
export function diaryPath(path: string, month: string, params: URLSearchParams) {
  const next = new URLSearchParams(params);
  next.set("month", month);
  next.delete("review");
  return `${path}?${next}`;
}

export function useDiaryContext(month: string) {
  const location = useLocation();
  const from = location.pathname === analysisPath ? analysisPath : spendingPath;
  return {
    diary: {
      month,
      from,
      search: location.search,
      hash: location.hash,
      filters: location.state?.filters,
    },
  };
}

export function useDiaryReturn(month: string) {
  const { state } = useLocation();
  const origin = state?.diary;
  const matches = origin?.month === month && validMonth(month);
  const review = matches && origin.from === analysisPath;
  return {
    to: validMonth(month)
      ? diaryPath(
          review ? analysisPath : spendingPath,
          month,
          new URLSearchParams(matches ? origin.search : ""),
        ) + (matches ? origin.hash : "")
      : spendingPath,
    state: matches ? { filters: origin.filters } : undefined,
    review,
  };
}

export function ExpenseHeader({
  month,
  selectMonth,
}: {
  month?: string;
  selectMonth: (value: string) => void;
}) {
  const state = useDiaryContext(month ?? "");
  return (
    <ReportHeader title="Расходы">
      {month && (
        <>
          <Link
            className="btn btn--secondary"
            to={importPath(month)}
            state={state}
            aria-label="Загрузить расходы"
          >
            <svg
              width="15"
              height="15"
              aria-hidden="true"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.7"
            >
              <path d="M12 15V3m-5 5 5-5 5 5M4 14v6h16v-6" />
            </svg>
            Загрузить
          </Link>
          <fieldset className={styles.monthControl} aria-label="Выбор месяца">
            <Button
              variant="ghost"
              aria-label="Предыдущий месяц"
              disabled={month <= "1000-01"}
              onClick={() => selectMonth(shiftMonth(month, -1))}
            >
              ‹
            </Button>
            <MonthSelect month={month} onChange={selectMonth} />
            <Button
              variant="ghost"
              aria-label="Следующий месяц"
              disabled={month >= currentMonth()}
              onClick={() => selectMonth(shiftMonth(month, 1))}
            >
              ›
            </Button>
          </fieldset>
        </>
      )}
    </ReportHeader>
  );
}

export function ExpenseTabs({ month: selectedMonth }: { month?: string } = {}) {
  const { pathname } = useLocation();
  const [params] = useSearchParams();
  const month = selectedMonth ?? params.get("month");
  const sections = [
    ["Месяц", spendingPath],
    ["Разбор", analysisPath],
  ] as const;
  return (
    <UiV2Tabs
      label="Раздел расходов"
      inheritMonth={false}
      tabs={sections.map(([label, path]) => ({
        label,
        to: month && validMonth(month) ? diaryPath(path, month, params) : path,
        active: pathname.replace(/\/$/, "") === path,
      }))}
    />
  );
}
