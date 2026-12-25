import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation } from "react-router";

import { getMonthWorkingStatus } from "../api/months";
import type { MonthWorkingStatus } from "../api/types";
import { formatDate, formatMonth } from "../lib/format";
import { queryKeys } from "../queryClient";
import { monthWorkspacePath } from "./monthSelection";
import styles from "./UiV2Page.module.css";
import { isQueryReady } from "./UiV2StateBlocks";

/** Sidebar link to the current working month and its completed section count. */
export function UiV2MonthPlate({
  loadStatus = true,
  workingStatus,
}: {
  loadStatus?: boolean;
  workingStatus?: MonthWorkingStatus;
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
      <Link aria-current={ariaCurrent} className={styles.monthPlate} to="/v2/close">
        <strong>Месяц</strong>
      </Link>
    );
  }
  const { month } = status;
  const closed = month.status === "closed";
  const title = formatMonth(month.year, month.month);
  const progress = `${status.completed_steps} из ${status.total_steps} шагов`;
  const state = closed ? `Закрыт · снимок ${formatDate(month.snapshot_date)}` : progress;
  return (
    <Link
      aria-current={ariaCurrent}
      aria-label={`Рабочий месяц: ${title}, ${state}`}
      className={styles.monthPlate}
      to={monthWorkspacePath(month.id)}
    >
      <span className={styles.monthPlateLabel}>Рабочий месяц</span>
      <strong>{title}</strong>
      <span className={styles.monthPlateStatus} data-state={closed ? "closed" : "progress"}>
        {state}
      </span>
      <span className={styles.monthPlateCompact} aria-hidden="true">
        {title} · {closed ? "Закрыт" : progress}
      </span>
    </Link>
  );
}
