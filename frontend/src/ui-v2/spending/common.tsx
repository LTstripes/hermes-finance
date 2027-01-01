import type { QueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Link } from "react-router";
import {
  type Coverage,
  type ExpenseType,
  type SpendingHistoryItem,
  type SpendingSource,
  type StatementCoverage,
  spendingApi,
} from "../../api/spending";
import type { MoneyValue } from "../../api/types";
import { Button, Select } from "../../components/ui";
import { triggerDownload } from "../../lib/download";
import { formatMonthKey, formatPercent, pluralRu } from "../../lib/format";
import { queryKeys } from "../../queryClient";
import { ReportMonthSelect } from "../ReportMonthSelect";
import sheet from "../ReportSheet.module.css";
import { moneyText } from "../valueFormat";
import { wholeMoneyText } from "../wholeMoney";
import styles from "./Spending.module.css";

export const spendingPath = "/v2/spending";

// Only the full comparison contains the diary. Rules can affect earlier months too.
export function invalidateDiaryComparison(cache: QueryClient) {
  // The lazy Capital section can render cached data before it starts a new read.
  void cache.resetQueries({ queryKey: queryKeys.closedReportComparison, exact: true });
}
export const typeLabels = {
  mandatory: "Обязательные",
  comfortable: "Комфорт",
  other: "Прочие",
} satisfies Record<ExpenseType, string>;
export const typeColors = {
  mandatory: "var(--c-mandatory)",
  comfortable: "var(--c-comfort)",
  other: "var(--c-other)",
};
export const types = ["mandatory", "comfortable", "other"] as const;
export const analysisSources = {
  alfa_csv: "Альфа",
  sber_pdf: "Сбер",
  manual_md: "Ручной файл",
  expense_entries: "Отчёт",
};
export const sourceLabels = {
  alfa: "Альфа",
  cash: "Наличные",
  sber: "Сбер · вручную",
  sber_pdf: "Сбер · выписка",
  manual_other: "Ручной файл, оплата не указана",
  month_entries: "Записи месяца",
} satisfies Record<SpendingSource, string>;
export const sources = [
  "alfa",
  "sber_pdf",
  "cash",
  "sber",
  "manual_other",
  "month_entries",
] as const;

export function currentMonth(now = new Date()) {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}
export function shiftMonth(month: string, offset: number) {
  const [year, number] = month.split("-").map(Number);
  const index = year * 12 + number - 1 + offset;
  return `${String(Math.floor(index / 12)).padStart(4, "0")}-${String((index % 12) + 1).padStart(2, "0")}`;
}
export function validMonth(month: string) {
  return /^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(month) && month <= currentMonth();
}
export function monthPath(month: string) {
  return `${spendingPath}?month=${month}`;
}
export function importPath(month: string, review = false) {
  return `${spendingPath}/import?month=${month}${review ? "&review=1" : ""}`;
}
export function shortDate(date?: string | null, year = false) {
  if (!date) return "без даты";
  const [y, m, d] = date.slice(0, 10).split("-");
  return `${d}.${m}${year ? `.${y}` : ""}`;
}
export function rangeText(coverage: Pick<Coverage, "from" | "to">) {
  return coverage.from && coverage.to
    ? `${shortDate(coverage.from)}–${shortDate(coverage.to)}`
    : "";
}
export function BankCoverage({ accounts }: { accounts?: StatementCoverage[] }) {
  if (!accounts?.length) return null;
  return (
    <span className={sheet.muted}>
      {accounts
        .map((account) =>
          [
            account.label,
            account.periods.length
              ? account.periods.map(rangeText).join(", ")
              : "период не подтверждён",
            account.full
              ? "весь месяц"
              : account.closing_unverified
                ? "частично, расхождение с шапкой"
                : "частично",
          ].join(" · "),
        )
        .join(" / ")}
    </span>
  );
}
export function coverageLabel(data: SpendingHistoryItem) {
  const included = data.included_sources;
  if (!data.loaded)
    return included.includes("expense_entries") ? "Только записи отчёта" : "Нет данных";
  const parts = [
    included.includes("alfa_csv") && "Альфа",
    included.includes("sber_pdf") && "Сбер",
    included.includes("manual_md") && "ручной файл",
    included.includes("expense_entries") && "записи отчёта",
  ]
    .filter(Boolean)
    .join(" + ");
  const label = parts ? parts[0].toUpperCase() + parts.slice(1) : "Нет учтённых операций";
  if (!data.partial) return label;
  return [label, "частично", rangeText(data.coverage)].filter(Boolean).join(" · ");
}
export function comparisonPeriod(months: { month: string }[]) {
  const start = months[0].month;
  const end = months[months.length - 1].month;
  const contiguous = shiftMonth(start, months.length - 1) === end;
  const names = months.map(({ month }, index) => {
    const name = formatMonthKey(month).toLowerCase();
    return index < months.length - 1 && month.slice(0, 4) === end.slice(0, 4)
      ? name.split(/\s/)[0]
      : name;
  });
  const period = contiguous && names.length > 1 ? `${names[0]}–${names.at(-1)}` : names.join(", ");
  return `${months.length} ${pluralRu(months.length, ["месяц", "месяца", "месяцев"])} · ${period}`;
}
export function isNonzero(value?: MoneyValue | null) {
  return value != null && /[1-9]/.test(value.amount);
}
export function ChartAmount({
  label,
  color,
  value,
}: {
  label: string;
  color?: string;
  value?: MoneyValue | null;
}) {
  return (
    <div className={styles.chartAmount}>
      <span>
        {color && <i aria-hidden="true" className={styles.swatch} style={{ background: color }} />}
        {label}
      </span>
      <strong className="num">{moneyText(value, "—")}</strong>
    </div>
  );
}
export function Money({
  value,
  empty = "—",
  exact = false,
}: {
  value?: MoneyValue | null;
  empty?: string;
  exact?: boolean;
}) {
  return (
    <span
      className={value?.amount.startsWith("-") ? `num ${styles.negative}` : "num"}
      title={value ? moneyText(value) : undefined}
    >
      {exact ? moneyText(value, empty) : wholeMoneyText(value, empty)}
    </span>
  );
}
export function signedPercent(value: string | null, category = false) {
  if (value == null) return "—";
  if (/^-?0(?:\.0+)?$/.test(value)) return category ? "= к среднему" : formatPercent(value);
  return `${value.startsWith("-") ? "▼" : "▲"} ${formatPercent(category ? value.replace(/^-/, "") : value, { signed: !category })}`;
}
export function MonthSelect({
  month,
  onChange,
  disabled,
}: {
  month: string;
  onChange: (month: string) => void;
  disabled?: boolean;
}) {
  const now = currentMonth();
  const months = Array.from({ length: 25 }, (_, offset) => shiftMonth(now, -offset));
  if (!months.includes(month)) months.push(month);
  return (
    <ReportMonthSelect
      label="Месяц"
      value={month}
      onChange={(event) => onChange(event.target.value)}
      disabled={disabled}
    >
      {months.map((value) => (
        <option key={value} value={value}>
          {formatMonthKey(value)}
        </option>
      ))}
    </ReportMonthSelect>
  );
}
export function Section({
  title,
  eyebrow,
  actions,
  children,
  id,
}: {
  title: string;
  eyebrow?: string;
  actions?: ReactNode;
  children: ReactNode;
  id?: string;
}) {
  return (
    <section className={sheet.section} id={id}>
      <div className={sheet.sectionHead}>
        <div>
          {eyebrow && <p className={sheet.eyebrow}>{eyebrow}</p>}
          <h2>{title}</h2>
        </div>
        {actions && <div className={sheet.sectionActions}>{actions}</div>}
      </div>
      {children}
    </section>
  );
}
export function TemplateButton({ month }: { month: string }) {
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  async function download() {
    setBusy(true);
    setFailed(false);
    try {
      const file = await spendingApi.template(month);
      triggerDownload(file.blob, file.filename);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Button variant="ghost" disabled={busy} onClick={() => void download()}>
        Скачать шаблон ручного файла
      </Button>
      {failed && <span role="alert">Не удалось скачать шаблон</span>}
    </>
  );
}
export function UploadLink({ month }: { month: string }) {
  return (
    <Link className="btn btn--primary" to={importPath(month)}>
      Загрузить расходы
    </Link>
  );
}
export function TypeSelect({
  value,
  onChange,
  label = "Тип",
  disabled,
}: {
  value: ExpenseType;
  onChange: (type: ExpenseType) => void;
  label?: string;
  disabled?: boolean;
}) {
  return (
    <Select
      aria-label={label}
      disabled={disabled}
      value={value}
      onChange={(event) => onChange(event.target.value as ExpenseType)}
    >
      {types.map((type) => (
        <option value={type} key={type}>
          {typeLabels[type]}
        </option>
      ))}
    </Select>
  );
}
