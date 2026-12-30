import type { MouseEvent } from "react";
import type { GuidedCloseStepId } from "../api/monthCloseWorkflow";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation } from "react-router";

import { getMonthWorkingStatus } from "../api/months";
import type { MonthWorkingStatus, ReportingMonth } from "../api/types";
import { formatDate, formatMonth } from "../lib/format";
import { queryKeys } from "../queryClient";
import { monthWorkspacePath } from "./monthSelection";
import styles from "./UiV2Page.module.css";
import { isQueryReady } from "./UiV2StateBlocks";

// Closed months display their snapshot date. Only a draft needs step counts.
export type PlateStatus = MonthWorkingStatus | { month: ReportingMonth & { status: "closed" } };

/** Sidebar link to the current working month and its completed section count. */
export function UiV2MonthPlate({
  loadStatus = true,
  workingStatus,
  recommendation,
  onNavigate,
}: {
  loadStatus?: boolean;
  workingStatus?: PlateStatus;
  recommendation?: { draft: ReportingMonth; step: GuidedCloseStepId };
  onNavigate?: (event: MouseEvent<HTMLAnchorElement>, to: string) => void;
}) {
  const { pathname, search } = useLocation();
  const client = useQueryClient();
  const statusQuery = useQuery({
    enabled: loadStatus && !workingStatus,
    queryKey: queryKeys.monthWorkingStatus,
    queryFn: ({ signal }) => getMonthWorkingStatus(signal),
  });
  // A delayed or paused read can still carry the count from before a write.
  // A settled read on another page may simply have aged beyond staleTime.
  const confirmed =
    loadStatus &&
    isQueryReady(statusQuery) &&
    !client.getQueryState(queryKeys.monthWorkingStatus)?.isInvalidated;
  const status = workingStatus ?? (confirmed ? statusQuery.data : undefined);
  const requestedMonths = new URLSearchParams(search).getAll("month");
  const selected = requestedMonths.length === 1 ? requestedMonths[0] : null;
  const routeMonth = /^\/v2\/(?:data\/months|reports)\/(\d+)$/.exec(pathname)?.[1];
  const onMonth = pathname === "/v2/close" || routeMonth !== undefined;
  const shownMonth = routeMonth ?? selected;
  const ariaCurrent =
    onMonth &&
    status?.month &&
    (shownMonth === String(status.month.id) ||
      (pathname === "/v2/close" && requestedMonths.length === 0)) &&
    (routeMonth !== undefined || requestedMonths.length <= 1)
      ? "page"
      : undefined;
  if (!status?.month) {
    return (
      <Link
        aria-current={ariaCurrent}
        className={styles.monthPlate}
        to="/v2/close"
        onClick={(e) => onNavigate?.(e, "/v2/close")}
      >
        <strong>Месяц</strong>
        {statusQuery.isError && <span>Статус недоступен</span>}
      </Link>
    );
  }
  const { month } = status;
  const closed = month.status === "closed";
  const title = formatMonth(month.year, month.month);
  const step =
    !closed &&
    recommendation?.draft.id === month.id &&
    recommendation.draft.year === month.year &&
    recommendation.draft.month === month.month &&
    recommendation.draft.snapshot_date === month.snapshot_date
      ? recommendation.step
      : undefined;
  const to = monthWorkspacePath(month.id, step);
  const steps = "total_steps" in status ? status : null;
  const progress = steps ? `${steps.completed_steps} из ${steps.total_steps} шагов` : "";
  const state = closed ? `Закрыт · снимок ${formatDate(month.snapshot_date)}` : progress;
  return (
    <Link
      aria-current={ariaCurrent}
      aria-label={`Рабочий месяц: ${title}, ${state}. ${closed ? "Открыть" : "Продолжить"}`}
      className={styles.monthPlate}
      to={to}
      onClick={(e) => onNavigate?.(e, to)}
      data-testid={step ? "v2-draft-action" : undefined}
    >
      <span className={styles.monthPlateLabel}>Рабочий месяц</span>
      <strong>{title}</strong>
      {!closed && steps && steps.total_steps > 0 && (
        <progress aria-hidden="true" max={steps.total_steps} value={steps.completed_steps} />
      )}
      <span className={styles.monthPlateStatus} data-state={closed ? "closed" : "progress"}>
        {state}
      </span>
      <span className={styles.next}>
        {closed ? "Открыть" : "Продолжить"} <span aria-hidden="true">→</span>
      </span>
      <span className={styles.monthPlateCompact} aria-hidden="true">
        <span>{title}</span>
        <span>{closed ? "Закрыт" : progress}</span>
      </span>
    </Link>
  );
}
