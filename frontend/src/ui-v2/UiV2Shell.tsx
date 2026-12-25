import {
  matchQuery,
  type Query,
  type QueryKey,
  useIsFetching,
  useQueryClient,
} from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef } from "react";
import { Link, useLocation } from "react-router";
import { subscribeApiWrites } from "../api/client";
import type { MonthWorkingStatus } from "../api/types";
import { Button } from "../components/ui";
import { queryKeys } from "../queryClient";
import { headlineKey, isUnfilteredOverviewParams, overviewQuery } from "./returns/overall";

import { screenTitle } from "./screenTitle";
import { rememberInstrumentScroll, restoreInstrumentScroll } from "./instrumentScroll";
import { UiV2BackToTop } from "./UiV2BackToTop";
import { UiV2MonthPlate } from "./UiV2MonthPlate";
import styles from "./UiV2Page.module.css";

export type UiV2Section = "home" | "capital" | "returns" | "data" | "income" | "spending";

const NATIVE_SECTIONS: Array<{ id: UiV2Section; label: string; icon: ReactNode; to: string }> = [
  {
    id: "home",
    label: "Мои финансы",
    icon: <path d="M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" />,
    to: "/v2",
  },
  {
    id: "capital",
    label: "Капитал",
    icon: (
      <>
        <rect height="18" rx="2" width="8" x="3" y="3" />
        <rect height="8" rx="2" width="8" x="13" y="3" />
        <rect height="8" rx="2" width="8" x="13" y="13" />
      </>
    ),
    to: "/v2/capital",
  },
  {
    id: "returns",
    label: "Доходность",
    icon: <path d="M3 17l6-6 4 4 8-8M15 7h6v6" />,
    to: "/v2/returns",
  },
  {
    id: "income",
    label: "Доход и планы",
    icon: (
      <>
        <rect height="16" rx="2" width="18" x="3" y="5" />
        <path d="M3 10h18M8 3v4M16 3v4" />
      </>
    ),
    to: "/v2/income",
  },
  {
    id: "spending",
    label: "Расходы",
    icon: (
      <>
        <path d="M4 7a2 2 0 0 1 2-2h11v4" />
        <rect height="12" rx="2" width="17" x="4" y="7" />
        <path d="M16 13h2" />
      </>
    ),
    to: "/v2/spending",
  },
  {
    id: "data",
    label: "Настройки",
    icon: (
      <>
        <path d="M4 7h10M18 7h2M4 17h2M10 17h10" />
        <circle cx="16" cy="7" r="2" />
        <circle cx="8" cy="17" r="2" />
      </>
    ),
    to: "/v2/data/overview",
  },
];

/**
 * Shared UI v2 shell: dark sidebar, one native section marked as the current
 * page and the working month plate.
 */
export function UiV2Shell({
  active,
  busy = false,
  localBusyRegion = false,
  children,
  header,
  onRefresh,
  showRefresh = true,
  loadMonthStatus = true,
  workingStatus,
  sidebarExtra,
}: {
  /** Explicit section for contextual routes outside a native section. */
  active?: UiV2Section;
  busy?: boolean;
  /** A narrower busy region leaves the page's live status available during loading. */
  localBusyRegion?: boolean;
  children: ReactNode;
  header: ReactNode;
  /** Optional page-specific refresh action, displayed in the shared header position. */
  onRefresh?: () => void | Promise<unknown>;
  showRefresh?: boolean;
  loadMonthStatus?: boolean;
  workingStatus?: MonthWorkingStatus;
  sidebarExtra?: ReactNode;
}) {
  const { pathname, search, hash } = useLocation();
  const main = useRef<HTMLElement>(null);
  useEffect(() => {
    document.title = `${screenTitle(pathname)} — Finance`;
  }, [pathname]);
  useEffect(() => {
    if (main.current && !busy)
      return restoreInstrumentScroll(pathname + search + hash, main.current);
  }, [pathname, search, hash, busy]);
  const queryClient = useQueryClient();
  const fetching = useIsFetching();
  useEffect(
    () =>
      subscribeApiWrites(({ pathname, method }) => {
        const returnsKeys = [headlineKey, overviewQuery.queryKey];
        // Creation changes no figures and has no reload to replace a cancelled
        // GET. Preserve both pending and settled projections, never on restore.
        if (method === "POST" && pathname === "/api/backups") {
          const predicate = (query: Query) =>
            !returnsKeys.some((queryKey) => matchQuery({ queryKey, exact: true }, query));
          void queryClient.cancelQueries({ type: "inactive", predicate });
          void queryClient.invalidateQueries({ refetchType: "none", predicate });
          return;
        }
        // Source commands own ACK -> GET and the subsequent catalogue refresh.
        // Invalidating these dependencies at transport completion retires the
        // source session before it can consume its own ACK (including lost ACKs).
        const sourceWrite =
          pathname.startsWith("/api/broker-months") ||
          /^\/api\/months\/\d+\/broker-sources$/.test(pathname);
        const sourceDependencies = ["accounts", "instruments", "broker-identity-mappings"];
        const predicate = sourceWrite
          ? (query: { queryKey: readonly unknown[] }) =>
              !sourceDependencies.includes(String(query.queryKey[0]))
          : undefined;
        // Retire saved projections without interrupting mounted forms or their
        // independent writer readbacks. An inactive pre-write response must not
        // make an obsolete cache entry reusable on the next navigation.
        void queryClient.cancelQueries({ type: "inactive" });
        // A pending Returns projection has no writer readback. Cancel before
        // invalidating: cancellation restores the state from before the GET.
        const returnsToRestart: QueryKey[] = returnsKeys.filter(
          (queryKey) => queryClient.isFetching({ queryKey, exact: true, type: "active" }) > 0,
        );
        // These commands run inside the instrument page. The card has no writer
        // readback of its own, and new provider evidence also changes bond coverage.
        const providerWrite =
          (method === "POST" &&
            /^\/api\/instruments\/reference\/by-isin\/[^/]+\/refresh$/.test(pathname)) ||
          (method === "PUT" &&
            /^\/api\/instruments\/reference\/by-isin\/[^/]+\/mapping$/.test(pathname));
        if (
          providerWrite ||
          (method === "POST" && pathname === "/api/owner-reference/bonds/apply")
        ) {
          const dependents = queryClient.getQueryCache().findAll({
            type: "active",
            predicate: ({ queryKey: [group, page] }) =>
              (group === "returns" && page === "instrument-card") ||
              (providerWrite && group === "bond-reference"),
          });
          for (const { queryKey } of dependents) returnsToRestart.push(queryKey);
        }
        for (const queryKey of returnsToRestart)
          void queryClient.cancelQueries({ queryKey, exact: true });
        void queryClient.invalidateQueries({ refetchType: "none", predicate });
        // Restore owns its full refresh, including the working month plate.
        if (pathname.startsWith("/api/backups")) return;
        // A filtered overview has no subtotal to re-enable its settled table
        // after a batch write. Restart only the mounted read, never the POST.
        if (
          pathname === "/api/instruments/reference/batch" &&
          !isUnfilteredOverviewParams(new URLSearchParams(search)) &&
          !returnsToRestart.includes(overviewQuery.queryKey)
        )
          returnsToRestart.push(overviewQuery.queryKey);
        for (const queryKey of returnsToRestart)
          void queryClient.refetchQueries({ queryKey, exact: true, type: "active" });
        void queryClient.refetchQueries({
          queryKey: queryKeys.monthWorkingStatus,
          exact: true,
          type: "active",
        });
      }),
    [queryClient, search],
  );
  const current =
    NATIVE_SECTIONS.find((section) =>
      section.id === "home"
        ? pathname === "/v2" || pathname === "/"
        : section.id === "data"
          ? (pathname === "/v2/data" || pathname.startsWith("/v2/data/")) &&
            !pathname.startsWith("/v2/data/months") &&
            pathname !== "/v2/data/payouts"
          : pathname === section.to || pathname.startsWith(`${section.to}/`),
    )?.id ?? active;
  return (
    <div className={styles.shell}>
      <a className={styles.skipLink} href="#v2-main">
        К содержанию
      </a>
      <aside className={styles.sidebar}>
        <Link className={styles.brand} to="/v2">
          <span className={styles.brandMark} aria-hidden="true">
            H
          </span>
          <span>
            Finance
            <small>
              {window.location.port === "18869" ? "Test · порт 18869" : "Только на этом компьютере"}
            </small>
          </span>
        </Link>
        <nav aria-label="Основная навигация" className={styles.navigation}>
          {NATIVE_SECTIONS.map((section) => (
            <Link
              aria-current={current === section.id ? "page" : undefined}
              key={section.id}
              to={section.to}
            >
              <svg
                aria-hidden="true"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                viewBox="0 0 24 24"
              >
                {section.icon}
              </svg>
              {section.label}
            </Link>
          ))}
        </nav>
        {sidebarExtra}
        <UiV2MonthPlate loadStatus={loadMonthStatus} workingStatus={workingStatus} />
      </aside>
      <div className={styles.workspace}>
        <main
          ref={main}
          onClickCapture={(event) => {
            const link = (event.target as HTMLElement).closest("a");
            if (link && new URL(link.href).pathname.startsWith("/v2/returns/instrument/"))
              rememberInstrumentScroll();
          }}
          aria-busy={busy && !localBusyRegion}
          className={styles.main}
          id="v2-main"
          tabIndex={-1}
        >
          <header className={styles.header}>
            {header}
            {showRefresh ? (
              <Button
                type="button"
                disabled={busy || fetching > 0}
                onClick={() => void (onRefresh ? onRefresh() : queryClient.invalidateQueries())}
              >
                Обновить
              </Button>
            ) : null}
          </header>
          {children}
        </main>
        <UiV2BackToTop targetId="v2-main" />
      </div>
    </div>
  );
}
