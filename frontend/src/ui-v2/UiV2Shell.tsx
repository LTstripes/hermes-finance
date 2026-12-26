import {
  matchQuery,
  type Query,
  type QueryKey,
  useIsFetching,
  useQueryClient,
} from "@tanstack/react-query";
import { type MouseEvent, type ReactNode, useEffect, useLayoutEffect, useRef } from "react";
import { Link, useLocation, useNavigationType } from "react-router";
import { subscribeApiWrites } from "../api/client";
import { investmentResultsKey } from "../api/investmentResults";
import type { MonthWorkingStatus } from "../api/types";
import { UiV2Tabs } from "./UiV2Tabs";
import { ThemeButton } from "./ThemeButton";
import { queryKeys } from "../queryClient";
import { headlineKey, isUnfilteredOverviewParams, overviewQuery } from "./returns/overall";

import { screenTitle } from "./screenTitle";
import { isSectionEntry, sectionEntry } from "./sectionEntry";
import { rememberInstrumentScroll, restoreInstrumentScroll } from "./instrumentScroll";
import { UiV2BackToTop } from "./UiV2BackToTop";
import { UiV2MonthPlate } from "./UiV2MonthPlate";
import styles from "./UiV2Page.module.css";

export type UiV2Section = "home" | "capital" | "returns" | "data" | "income" | "spending";

const NATIVE_SECTIONS: Array<{ id: UiV2Section; label: string; icon: ReactNode; to: string }> = [
  {
    id: "home",
    label: "Обзор",
    icon: <path d="M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" />,
    to: "/v2",
  },
  {
    id: "capital",
    label: "Портфель",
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
    id: "income",
    label: "Доходы",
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

/** The URL still belongs to the existing screen. Grouping it never rewrites a deep link. */
export function primarySection(pathname: string, active?: UiV2Section): UiV2Section | undefined {
  if (pathname === "/" || pathname === "/v2" || pathname === "/v2/") return "home";
  if (/^\/v2\/(?:capital|returns)(?:\/|$)/.test(pathname)) return "capital";
  if (/^\/v2\/(?:income|data\/payouts)(?:\/|$)/.test(pathname)) return "income";
  if (/^\/v2\/spending(?:\/|$)/.test(pathname)) return "spending";
  if (/^\/v2\/(?:close|reports|data\/months)(?:\/|$)/.test(pathname)) return undefined;
  if (/^\/v2\/data(?:\/|$)/.test(pathname)) return "data";
  return active === "returns" ? "capital" : active;
}

type GuardLink = (event: MouseEvent<HTMLAnchorElement>, to: string) => void;

function PortfolioTabs({ onNavigate }: { onNavigate?: GuardLink }) {
  const { pathname, search, hash } = useLocation();
  const returns = pathname.startsWith("/v2/returns");
  const change = pathname === "/v2/capital" && hash === "#capital-change-title";
  const context = new URLSearchParams(search);
  const params = new URLSearchParams();
  for (const key of ["month", "months"]) {
    const values = context.getAll(key);
    for (const value of values) params.append(key, value);
  }
  const capital = `/v2/capital${returns ? (params.size ? `?${params}` : "") : search}`;
  const results = new URLSearchParams({ view: "results" });
  for (const [key, value] of params) results.append(key, value);
  return (
    <UiV2Tabs
      label="Разделы портфеля"
      inheritMonth={false}
      onNavigate={onNavigate}
      tabs={[
        { label: "Состав", to: capital, active: !returns && !change },
        {
          label: "Доходность",
          to: returns ? pathname + search + hash : `/v2/returns?${results}`,
          active: returns,
        },
        {
          label: "Изменение",
          to: `${capital}#capital-change-title`,
          active: change,
          startAtTop: true,
        },
      ]}
    />
  );
}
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
  monthPlate,
  onNavigate,
}: {
  /** Explicit section for contextual routes outside a native section. */
  active?: UiV2Section;
  busy?: boolean;
  /** A narrower busy region leaves the page's live status available during loading. */
  localBusyRegion?: boolean;
  children: ReactNode;
  header: ReactNode;
  /** Optional page-specific refresh action, displayed in the sidebar. */
  onRefresh?: () => void | Promise<unknown>;
  showRefresh?: boolean;
  loadMonthStatus?: boolean;
  workingStatus?: MonthWorkingStatus;
  sidebarExtra?: ReactNode;
  monthPlate?: ReactNode;
  onNavigate?: GuardLink;
}) {
  const location = useLocation();
  const { pathname, search, hash } = location;
  const navigation = useNavigationType();
  const entry = navigation !== "POP" && isSectionEntry(location) ? location.key : null;
  const main = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (entry) window.scrollTo({ top: 0, behavior: "instant" });
  }, [entry]);
  useEffect(() => {
    document.title = `${screenTitle(pathname)} — Finance`;
  }, [pathname]);
  useEffect(() => {
    if (!entry && main.current && !busy)
      return restoreInstrumentScroll(pathname + search + hash, main.current);
  }, [pathname, search, hash, busy, entry]);
  const queryClient = useQueryClient();
  const fetching = useIsFetching();
  useEffect(
    () =>
      subscribeApiWrites(({ pathname, method }) => {
        const returnsKeys = [
          headlineKey,
          overviewQuery.queryKey,
          ...queryClient
            .getQueryCache()
            .findAll({ queryKey: investmentResultsKey })
            .map((query) => query.queryKey),
        ];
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
  const current = primarySection(pathname, active);
  const portfolio = current === "capital" && !pathname.startsWith("/v2/returns/instrument/");
  function refresh() {
    if (showRefresh && !onRefresh) return queryClient.invalidateQueries();
    // A screen with its own refresh policy (e.g. an import in progress) retains it.
    if (showRefresh) void onRefresh?.();
    return queryClient.invalidateQueries({ queryKey: queryKeys.monthWorkingStatus, exact: true });
  }
  return (
    <div className={styles.shell}>
      <a className={styles.skipLink} href="#v2-main">
        К содержанию
      </a>
      <div className={styles.sidebarDock}>
        <aside className={styles.sidebar}>
          <Link
            className={styles.brand}
            to="/v2"
            {...(current !== "home" && sectionEntry("/v2"))}
            onClick={(e) => onNavigate?.(e, "/v2")}
          >
            <span className={styles.brandMark} aria-hidden="true">
              H
            </span>
            <span>
              Finance
              <small>
                {window.location.port === "18869"
                  ? "Test · порт 18869"
                  : "Только на этом компьютере"}
              </small>
            </span>
          </Link>
          <nav aria-label="Основная навигация" className={styles.navigation}>
            {NATIVE_SECTIONS.map((section) => (
              <Link
                aria-current={current === section.id ? "page" : undefined}
                key={section.id}
                to={section.to}
                {...(current !== section.id && sectionEntry(section.to))}
                onClick={(e) => onNavigate?.(e, section.to)}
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
          {monthPlate ?? (
            <UiV2MonthPlate
              loadStatus={loadMonthStatus}
              workingStatus={workingStatus}
              onNavigate={onNavigate}
            />
          )}
          <div className={styles.sideActions}>
            <Link
              to="/v2/reports"
              aria-current={pathname === "/v2/reports" ? "page" : undefined}
              onClick={(e) => onNavigate?.(e, "/v2/reports")}
            >
              <svg aria-hidden="true" viewBox="0 0 24 24">
                <path d="M3 4h18v4H3zM5 8v12h14V8M10 12h4" />
              </svg>
              Все месяцы →
            </Link>
            <button
              type="button"
              disabled={busy || fetching > 0 || (!showRefresh && !loadMonthStatus)}
              onClick={() => void refresh()}
            >
              <svg aria-hidden="true" viewBox="0 0 24 24">
                <path d="M20 11a8 8 0 1 0-2 6M20 4v7h-7" />
              </svg>
              {showRefresh ? "Обновить" : "Обновить месяц"}
            </button>
            <ThemeButton />
          </div>
        </aside>
        <UiV2BackToTop targetId="v2-main" />
      </div>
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
          {header && <header className={styles.header}>{header}</header>}
          {portfolio && <PortfolioTabs onNavigate={onNavigate} />}
          {children}
        </main>
      </div>
    </div>
  );
}
