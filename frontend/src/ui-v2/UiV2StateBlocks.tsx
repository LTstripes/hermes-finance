import type { ReactNode } from "react";

import type { ReportingMonth } from "../api/types";
import { formatDate, formatMonth } from "../lib/format";
import styles from "./UiV2Page.module.css";

/** A read model counts as confirmed only when it is settled and not paused. */
export function isQueryReady(query: {
  isPending: boolean;
  isFetching: boolean;
  isError: boolean;
  fetchStatus: string;
}): boolean {
  return !query.isPending && !query.isFetching && !query.isError && query.fetchStatus !== "paused";
}

export function UiV2Notice({
  title,
  children,
  retry,
  alert = false,
  headingLevel = 2,
}: {
  title: string;
  children: ReactNode;
  retry?: () => void;
  alert?: boolean;
  headingLevel?: 2 | 3 | 4;
}) {
  const Heading = `h${headingLevel}` as "h2" | "h3" | "h4";
  return (
    <section className={styles.notice} role={retry || alert ? "alert" : undefined}>
      <Heading>{title}</Heading>
      <p>{children}</p>
      {retry ? (
        <button className={styles.secondaryButton} onClick={retry} type="button">
          Повторить
        </button>
      ) : null}
    </section>
  );
}

export function UiV2WidgetState({
  title = "Данные временно недоступны",
  retry,
}: {
  title?: string;
  retry?: () => void;
}) {
  return (
    <div className={styles.widgetState} role={retry ? "alert" : "status"}>
      <p>{title}</p>
      {retry ? (
        <button onClick={retry} type="button">
          Повторить
        </button>
      ) : null}
    </div>
  );
}

export function UiV2Loading({ label }: { label: string }) {
  return (
    <p className={styles.loading} role="status">
      {label}
    </p>
  );
}

/** Stable page geometry while the first authoritative read is in flight. */
export function UiV2Skeleton({
  label,
  expectedTime = false,
}: {
  label: string;
  expectedTime?: boolean;
}) {
  return (
    <div className={styles.skeleton} role="status" aria-busy="true" aria-label={label}>
      <span className={styles.skeletonLabel}>{label}</span>
      <div aria-hidden="true">
        <div className={styles.skeletonNumber} />
        <div className={styles.skeletonTiles}>
          <span />
          <span />
          <span />
        </div>
        <div className={styles.skeletonRows}>
          {Array.from({ length: 5 }, (_, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: Fixed decorative placeholders.
            <span key={index} />
          ))}
        </div>
      </div>
      {expectedTime && <p>Обычно до 15 секунд.</p>}
    </div>
  );
}

export function UiV2ReportContext({
  children,
  kind = "current",
  month,
  source,
  status,
}: {
  children?: ReactNode;
  /** `historical` is used only by the historical report route; never for current state. */
  kind?: "current" | "historical";
  month: ReportingMonth;
  source?: string;
  status?: string;
}) {
  return (
    <div className={styles.reportContext} data-context={kind} data-testid="v2-report-context">
      <span className={styles.closedBadge}>
        {kind === "historical" ? "Исторический отчёт" : "Закрытый отчёт"}
      </span>
      {status ? <span className={styles.reportStatus}>{status}</span> : null}
      <span>{formatMonth(month.year, month.month)}</span>
      <span className={styles.contextDivider} aria-hidden="true">
        ·
      </span>
      <span>Снимок {formatDate(month.snapshot_date)}</span>
      {source ? (
        <>
          <span className={styles.contextDivider} aria-hidden="true">
            ·
          </span>
          <span>Источник: {source}</span>
        </>
      ) : null}
      {children}
    </div>
  );
}
