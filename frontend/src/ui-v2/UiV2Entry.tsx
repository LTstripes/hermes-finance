import { Component, lazy, type ReactNode, Suspense, useLayoutEffect } from "react";
import { QueryObserver, useQuery, useQueryClient } from "@tanstack/react-query";
import { incomeMonths, incomeOverview, incomeTotal } from "./incomeQueries";
import { payoutSelection } from "./payoutPeriod";
import { latestClosedMonth } from "./monthSelection";
import { Navigate, useLocation, useSearchParams, useParams } from "react-router";
import { ReturnsMonthRedirect } from "./returns/ReturnsMonthRedirect";
import { validIsin } from "./returns/navigation";
import { readDisplayNames } from "./returns/dashboard";
import { instrumentCardQuery } from "./returns/cards";
import { usePortfolioRead } from "./portfolio/usePortfolioRead";
import { useAnalysisRead } from "./spending/useAnalysisRead";
import { getHomeSummary } from "./returns/homeSummary";
import { headlineKey, isUnfilteredOverviewParams, overviewQuery } from "./returns/overall";
import { useReturnsInvalidated } from "./returns/useReturnsInvalidated";

import { UiV2Shell } from "./UiV2Shell";
import { UiV2Skeleton } from "./UiV2StateBlocks";
import { screenTitle } from "./screenTitle";

const UiV2PayoutForecastPage = lazy(() => import("./UiV2PayoutForecastPage"));

const UiV2Page = lazy(() => import("./UiV2Page"));
const UiV2CapitalPage = lazy(() => import("./UiV2CapitalPage"));
const UiV2CapitalAllocationPage = lazy(() => import("./UiV2CapitalAllocationPage"));
const UiV2ReturnsAccountPage = lazy(() => import("./UiV2ReturnsAccountPage"));
const UiV2ReturnsPage = lazy(() => import("./UiV2ReturnsPage"));
const UiV2ReturnsInstrumentPage = lazy(() => import("./UiV2ReturnsInstrumentPage"));
const UiV2ReportsPage = lazy(() => import("./UiV2ReportsPage"));
const UiV2ReportPage = lazy(() => import("./UiV2ReportPage"));
const UiV2ClosePage = lazy(() => import("./UiV2ClosePage"));
const UiV2DataSourcesPage = lazy(() => import("./UiV2DataSourcesPage"));
const UiV2DataOverviewPage = lazy(() => import("./UiV2DataOverviewPage"));
const UiV2SourceIntakePage = lazy(() => import("./UiV2SourceIntakePage"));
const UiV2MonthsPage = lazy(() => import("./UiV2MonthsPage"));

const UiV2DataCatalogsPage = lazy(() => import("./UiV2DataCatalogsPage"));
const UiV2DataFilesPage = lazy(() => import("./UiV2DataFilesPage"));
const UiV2DataAppPage = lazy(() => import("./UiV2DataAppPage"));
const UiV2IncomePage = lazy(() => import("./UiV2IncomePage"));
const SpendingReservePage = lazy(() => import("./spending/SpendingReservePage"));
const SpendingPage = lazy(() => import("./spending/SpendingPage"));
const SpendingImportPage = lazy(() => import("./spending/SpendingImportPage"));
const SpendingRulesPage = lazy(() => import("./spending/SpendingRulesPage"));
const DiaryAnalysisPage = lazy(() => import("./spending/DiaryAnalysisPage"));
const UiV2GoalsPage = lazy(() => import("./UiV2GoalsPage"));
const UiV2TaxIisPage = lazy(() => import("./UiV2TaxIisPage"));
const UiV2ScenarioLabPage = lazy(() => import("./UiV2ScenarioLabPage"));

export class UiV2ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  override render() {
    if (this.state.failed) {
      return (
        <section className="state-block" role="alert">
          <h1>Основной интерфейс не загрузился</h1>
          <p>Обнови страницу, чтобы повторить загрузку. Сохранённые данные не изменены.</p>
          <button onClick={() => window.location.reload()} type="button">
            Повторить загрузку
          </button>
        </section>
      );
    }
    return this.props.children;
  }
}

export function UiV2LoadingFallback() {
  const { pathname } = useLocation();
  return (
    <UiV2Shell
      busy
      header={<h1>{screenTitle(pathname)}</h1>}
      showRefresh={false}
      loadMonthStatus={false}
    >
      <UiV2Skeleton label="Загружаем раздел…" />
    </UiV2Shell>
  );
}

function SuspenseFrame({ children }: { children: ReactNode }) {
  return (
    <UiV2ErrorBoundary>
      <Suspense fallback={<UiV2LoadingFallback />}>{children}</Suspense>
    </UiV2ErrorBoundary>
  );
}

export function UiV2PayoutForecastEntry() {
  useQuery(incomeMonths);
  return (
    <SuspenseFrame>
      <UiV2PayoutForecastPage />
    </SuspenseFrame>
  );
}

export function UiV2Entry() {
  return (
    <SuspenseFrame>
      <UiV2Page />
    </SuspenseFrame>
  );
}

export function UiV2CapitalEntry() {
  return (
    <SuspenseFrame>
      <UiV2CapitalPage />
    </SuspenseFrame>
  );
}

export function UiV2CapitalAllocationEntry() {
  return (
    <SuspenseFrame>
      <UiV2CapitalAllocationPage />
    </SuspenseFrame>
  );
}

export function UiV2ReturnsAccountEntry() {
  const [params] = useSearchParams();
  if (params.has("month") && !params.has("start") && !params.has("end"))
    return <ReturnsMonthRedirect />;
  return (
    <SuspenseFrame>
      <UiV2ReturnsAccountPage />
    </SuspenseFrame>
  );
}

const AssetResult = lazy(() => import("./returns/AssetResult"));
const PortfolioResults = lazy(() => import("./portfolio/PortfolioResults"));

function PortfolioResultsEntry() {
  const read = usePortfolioRead();
  return (
    <SuspenseFrame>
      <PortfolioResults read={read} />
    </SuspenseFrame>
  );
}

export function UiV2ReturnsEntry() {
  const location = useLocation();
  const [params] = useSearchParams();
  if ((!location.search && !location.hash) || params.get("view") === "results")
    return <PortfolioResultsEntry />;
  if (params.get("view") === "portfolio")
    return (
      <SuspenseFrame>
        <AssetResult />
      </SuspenseFrame>
    );
  if (params.has("month") && !params.has("start") && !params.has("end"))
    return <ReturnsMonthRedirect />;
  if (["scope", "start", "end", "period", "month", "categories"].some((key) => params.has(key)))
    return <Navigate replace to={`/v2/returns/account${location.search}${location.hash}`} />;
  const isin = params.getAll("isin").length === 1 ? params.get("isin") : null;
  if (validIsin(isin)) {
    const next = new URLSearchParams(params);
    next.delete("isin");
    if (!next.has("back"))
      next.set("back", params.has("capital_account") ? "/v2/capital" : "/v2/returns");
    return <Navigate replace to={`/v2/returns/instrument/${isin}?${next}${location.hash}`} />;
  }
  return <ReturnsOverviewEntry unfiltered={isUnfilteredOverviewParams(params)} />;
}

function ReturnsOverviewEntry({ unfiltered }: { unfiltered: boolean }) {
  const client = useQueryClient();
  const invalidated = useReturnsInvalidated(headlineKey);
  const overviewInvalidated = useReturnsInvalidated(overviewQuery.queryKey);
  const needsHeadline =
    unfiltered &&
    (overviewInvalidated || !client.getQueryData(overviewQuery.queryKey)) &&
    (!client.getQueryData(headlineKey) || invalidated);
  // Subscribe before Home's passive cleanup can abort the same pending GET.
  // The page consumes the result when its chunk loads. Leaving still cancels it.
  useLayoutEffect(() => {
    if (!needsHeadline) return;
    const observer = new QueryObserver(client, {
      queryKey: headlineKey,
      queryFn: ({ signal }) => getHomeSummary(signal),
      staleTime: 5 * 60 * 1000,
    });
    const unsubscribe = observer.subscribe(() => {});
    // Direct invalidation may have no refetch. Retire only a read that was
    // already pending at invalidation, before Refresh can start a new GET.
    const stopInvalidation = client.getQueryCache().subscribe((event) => {
      if (
        event.type !== "updated" ||
        event.action.type !== "invalidate" ||
        event.query !== observer.getCurrentQuery() ||
        event.query.state.fetchStatus === "idle"
      )
        return;
      const selection = { queryKey: headlineKey, exact: true };
      void client.cancelQueries(selection);
      void client.invalidateQueries(selection);
    });
    return () => {
      stopInvalidation();
      unsubscribe();
    };
  }, [client, needsHeadline]);
  return (
    <SuspenseFrame>
      <UiV2ReturnsPage />
    </SuspenseFrame>
  );
}

export function UiV2ReturnsInstrumentEntry() {
  const { isin } = useParams();
  useQuery(instrumentCardQuery(isin ?? ""));
  return (
    <SuspenseFrame>
      <UiV2ReturnsInstrumentPage accountLabels={readDisplayNames()} />
    </SuspenseFrame>
  );
}

export function UiV2DataSourcesEntry() {
  return (
    <SuspenseFrame>
      <UiV2DataSourcesPage />
    </SuspenseFrame>
  );
}

export function UiV2DataOverviewEntry() {
  return (
    <SuspenseFrame>
      <UiV2DataOverviewPage />
    </SuspenseFrame>
  );
}

export function UiV2SourceIntakeEntry() {
  return (
    <SuspenseFrame>
      <UiV2SourceIntakePage />
    </SuspenseFrame>
  );
}

export function UiV2MonthsEntry() {
  return (
    <SuspenseFrame>
      <UiV2MonthsPage />
    </SuspenseFrame>
  );
}

export function UiV2MonthEditorEntry() {
  const { monthId } = useParams();
  const location = useLocation();
  const query = new URLSearchParams(location.search);
  const sections = query.getAll("section");
  const section =
    sections.length === 0 ? "general" : sections.length === 1 ? sections[0] : "invalid";
  query.delete("section");
  query.set("month", monthId ?? "invalid");
  query.set("panel", section);
  return <Navigate replace to={`/v2/close?${query}${location.hash}`} />;
}

export function UiV2DataCatalogsEntry() {
  return (
    <SuspenseFrame>
      <UiV2DataCatalogsPage />
    </SuspenseFrame>
  );
}

export function UiV2DataFilesEntry() {
  return (
    <SuspenseFrame>
      <UiV2DataFilesPage />
    </SuspenseFrame>
  );
}

export function UiV2DataAppEntry() {
  return (
    <SuspenseFrame>
      <UiV2DataAppPage />
    </SuspenseFrame>
  );
}

export function UiV2ReportsEntry() {
  return (
    <SuspenseFrame>
      <UiV2ReportsPage />
    </SuspenseFrame>
  );
}

export function UiV2ReportEntry() {
  return (
    <SuspenseFrame>
      <UiV2ReportPage />
    </SuspenseFrame>
  );
}

export function UiV2CloseEntry() {
  return (
    <SuspenseFrame>
      <UiV2ClosePage />
    </SuspenseFrame>
  );
}

export function UiV2IncomeEntry() {
  // Fetch the first figures while the page module and its chart code are loading.
  const months = useQuery(incomeMonths);
  const month = latestClosedMonth(months.data ?? []);
  const monthId = month?.id ?? null;
  const [params] = useSearchParams();
  useQuery(incomeTotal(monthId));
  useQuery(
    incomeOverview(
      monthId,
      payoutSelection(params, month, params.get("forecast") === "history", 30).from,
    ),
  );
  return (
    <SuspenseFrame>
      <UiV2IncomePage />
    </SuspenseFrame>
  );
}

function AnalysisEntry() {
  const read = useAnalysisRead();
  return (
    <SuspenseFrame>
      <DiaryAnalysisPage read={read} />
    </SuspenseFrame>
  );
}

export function SpendingEntry({
  screen,
}: {
  screen: "month" | "import" | "rules" | "reserve" | "analysis";
}) {
  if (screen === "analysis") return <AnalysisEntry />;
  const Page = {
    month: SpendingPage,
    import: SpendingImportPage,
    rules: SpendingRulesPage,
    reserve: SpendingReservePage,
  }[screen];
  return (
    <SuspenseFrame>
      <Page />
    </SuspenseFrame>
  );
}

export function UiV2GoalsEntry() {
  return (
    <SuspenseFrame>
      <UiV2GoalsPage />
    </SuspenseFrame>
  );
}

export function UiV2TaxIisEntry() {
  return (
    <SuspenseFrame>
      <UiV2TaxIisPage />
    </SuspenseFrame>
  );
}

export function UiV2ScenarioLabEntry() {
  return (
    <SuspenseFrame>
      <UiV2ScenarioLabPage />
    </SuspenseFrame>
  );
}
