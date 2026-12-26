import type { ComponentProps, ReactNode } from "react";
import type { ReportingMonth } from "../api/types";
import { formatMonth } from "../lib/format";
import { labelOf, MONTH_STATUS_LABELS } from "../lib/labels";
import styles from "./ReportMonthSelect.module.css";

/** Only page-wide context goes here. Local charts and exports keep their own period. */
export function ReportHeader({
  title,
  children,
  actions,
}: {
  title: string;
  children?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className={styles.header}>
      <h1>{title}</h1>
      {actions}
      {children}
    </div>
  );
}

/** Each screen still owns its available dates, URL, selection and write guards. */
export function ReportMonthSelect({
  label = "Отчётный месяц",
  ...props
}: ComponentProps<"select"> & { label?: string }) {
  return (
    <label className={styles.month} htmlFor={props.id}>
      {label}
      <select {...props} />
    </label>
  );
}

export function ReportMonthOptions({ months }: { months: ReportingMonth[] }) {
  return months.map((month) => (
    <option key={month.id} value={month.id}>
      {formatMonth(month.year, month.month)} · {labelOf(MONTH_STATUS_LABELS, month.status)}
    </option>
  ));
}
