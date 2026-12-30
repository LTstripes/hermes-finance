import { lastDayOfMonth } from "../../lib/period";
import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import { investmentResultsQuery, type InvestmentSelection } from "../../api/investmentResults";
import type { ReportingMonth } from "../../api/types";
import sheet from "../ReportSheet.module.css";
import { Benchmark } from "../returns/Benchmark";
import { InstrumentReferenceBatchAction } from "../returns/InstrumentReferenceBatchAction";
import { periodLabel } from "../returns/model";
import { validIsin } from "../returns/navigation";
import { portfolioLink } from "../returns/portfolioSelection";
import { useReturnsInvalidated } from "../returns/useReturnsInvalidated";
import { Segmented } from "../SelectionIndicator";
import { UiV2Shell } from "../UiV2Shell";
import { UiV2Loading, UiV2Notice, UiV2WidgetState, isQueryReady } from "../UiV2StateBlocks";
import { classNames, periodName } from "./investmentPresentation";
import styles from "./Portfolio.module.css";
import { PortfolioTitle } from "./PortfolioTitle";
import { periods, type usePortfolioRead } from "./usePortfolioRead";
import { ResultChart, useResultSeries } from "./ResultChart";
import { StatementCalendar } from "./StatementCalendar";
import { ResultFigures } from "./ResultFigures";
import { ResultInstruments } from "./ResultInstruments";

type Read = ReturnType<typeof usePortfolioRead>;

function workingMonth({ query, reports }: Read) {
  // The calendar is newest first, independently of the selected period.
  // A newer draft always needs the server's readiness checklist.
  const newest = reports[0];
  if (isQueryReady(query) && !query.isStale && newest?.status === "closed")
    return { month: { ...newest, status: "closed" as const } };
}

function SelectedResults({ month, read }: { month: ReportingMonth; read: Read }) {
  const [params, setParams] = useSearchParams();
  const { pathname, search, hash } = useLocation();
  const { reports, account, asset, months, invalid, unfiltered } = read;
  const stale = useReturnsInvalidated(read.key);
  const available =
    !stale && unfiltered.isSuccess && unfiltered.data.snapshot_date === month.snapshot_date
      ? unfiltered.data.windows.find((w) => w.months === months)
      : null;
  const selection: InvestmentSelection = {
    reportingMonthId: month.id,
    months: [months ?? 12],
    scopes: account ? [account] : undefined,
    assetClasses: asset ? [asset] : undefined,
  };
  const filtered = Boolean(asset || account);
  const validAccount = !account || !!available?.accounts?.some((a) => a.id === account);
  const detail = investmentResultsQuery(selection);
  const query = useQuery({
    ...detail,
    enabled: filtered && !!available && validAccount,
  });
  // Bars need the closed reports and validated selection. Rates still need
  // the actual position scopes and valuation dates returned by the server.
  const series = useResultSeries(
    selection,
    month,
    reports,
    !invalid && validAccount && !unfiltered.isError,
  );
  const filteredStale = useReturnsInvalidated(detail.queryKey);
  const window = filtered
    ? validAccount &&
      available &&
      !filteredStale &&
      query.isSuccess &&
      query.data.snapshot_date === month.snapshot_date
      ? query.data.windows[0]
      : null
    : available;
  const busy = unfiltered.isFetching || (filtered && query.isFetching);
  const isins = [
    ...new Set(window?.positions?.flatMap((p) => (validIsin(p.isin) ? [p.isin] : [])) ?? []),
  ];
  // BrowserRouter writes history synchronously, but can commit an older render
  // between two clicks. Keep composing from our latest URL until it catches up.
  const browserRoute = useRef(document.location.pathname === pathname);
  const pending = useRef<{ from: URLSearchParams; to: URLSearchParams } | null>(null);
  const change = (values: Record<string, string | null>, replace = true) => {
    const last = pending.current;
    const live = document.location;
    const latest =
      last && (browserRoute.current ? live.search === `?${last.to}` : last.from === params);
    // Another navigation (e.g. Back or a month change) has already taken over.
    if (browserRoute.current && (live.pathname !== pathname || (live.search !== search && !latest)))
      return;
    const next = new URLSearchParams(latest ? last.to : params);
    next.set("view", "results");
    next.set("month", String(month.id));
    for (const [name, value] of Object.entries(values))
      if (value) next.set(name, value);
      else next.delete(name);
    pending.current = { from: params, to: next };
    setParams(next, { replace, preventScrollReset: true });
  };
  const update = (name: string, value: string) =>
    change({ [name]: value, instrument: null, page: null }, false);
  const calendar = new URLSearchParams(params);
  calendar.set("view", "results");
  calendar.set("statement_year", "1");
  return (
    <UiV2Shell
      active="returns"
      busy={busy}
      workingStatus={workingMonth(read)}
      header={<PortfolioTitle month={month} months={reports} />}
    >
      <div className={sheet.sheet}>
        <div className={styles.footer}>
          <div className={styles.toolbar}>
            <select
              aria-label="Счёт"
              value={account}
              onChange={(event) => update("account", event.target.value)}
            >
              <option value="">Все счета</option>
              {account && !validAccount && (
                <option value={account}>{available ? "Счёт недоступен" : "Проверяем счёт…"}</option>
              )}
              {available?.accounts?.map((group) => (
                <option key={group.id} value={group.id}>
                  {group.label}
                </option>
              ))}
            </select>
            <select
              aria-label="Класс активов"
              value={asset ?? ""}
              onChange={(event) => update("asset_class", event.target.value)}
            >
              <option value="">Все активы</option>
              {Object.entries(classNames).map(([id, label]) => (
                <option key={id} value={id}>
                  {label}
                </option>
              ))}
            </select>
            <Link to={`${pathname}?${calendar}`}>Год по выпискам →</Link>
          </div>
          <Segmented aria-label="Период доходности">
            {periods.map((value) => (
              <button
                type="button"
                key={value}
                aria-pressed={value === months}
                onClick={() => update("months", String(value))}
              >
                {periodName(month, value)}
              </button>
            ))}
          </Segmented>
        </div>
        {invalid || (available && !validAccount) ? (
          <UiV2Notice title="Выбранный период или счёт недоступен">
            <Link to={`/v2/returns?view=results&month=${month.id}`}>Показать все счета →</Link>
          </UiV2Notice>
        ) : window ? (
          <>
            <ResultFigures
              key={[month.id, months, account, asset].join("/")}
              window={window}
              account={account}
              asset={asset}
            >
              {window.months > 1 && (
                <ResultChart
                  window={window}
                  current={
                    filtered ? undefined : unfiltered.data?.windows.find((w) => w.months === 1)
                  }
                  series={series}
                />
              )}
            </ResultFigures>
            <ResultInstruments window={window} month={month} change={change} />
            {window.months === 1 && (
              <small className={sheet.muted}>Границы оценок · {periodLabel(window.period)}</small>
            )}
          </>
        ) : busy ? (
          <UiV2Loading label="Загружаем результат инвестиций…" />
        ) : (
          <UiV2WidgetState
            title="Не удалось загрузить результат инвестиций"
            retry={() => void (available && filtered ? query : unfiltered).refetch()}
          />
        )}
        <div className={sheet.section}>
          <Benchmark
            expanded={hash === "#benchmark"}
            initialId={
              account ? window?.positions?.find((p) => p.account === account)?.account_id : null
            }
          />
          <details className={styles.options}>
            <summary>Дополнительные действия</summary>
            <div className={styles.lines}>
              {isins.length > 0 && (
                <InstrumentReferenceBatchAction key={isins.join("/")} isins={isins} />
              )}
              <Link to={portfolioLink()}>Настроить состав и даты</Link>
              <Link to="/v2/returns?view=overview">
                Брокерские счета за всю историю и операции с золотом
              </Link>
              <Link to="/v2/returns/account">История по месяцам</Link>
              <Link to="/v2/returns/account?scope=portfolio&diagnostics=performance">
                Проверить данные расчёта
              </Link>
            </div>
          </details>
        </div>
      </div>
    </UiV2Shell>
  );
}

export default function PortfolioResults({ read }: { read: Read }) {
  const [params] = useSearchParams();
  const { pathname } = useLocation();
  const { query, month, reports } = read;
  if (month && !query.isError && params.get("statement_year") === "1") {
    const regular = new URLSearchParams(params);
    regular.delete("statement_year");
    return (
      <UiV2Shell
        active="returns"
        workingStatus={workingMonth(read)}
        header={<PortfolioTitle month={month} months={reports} />}
      >
        <StatementCalendar
          key={month.id}
          end={lastDayOfMonth(month.year, month.month)}
          back={`${pathname}?${regular}`}
        />
      </UiV2Shell>
    );
  }
  if (month && !query.isError) return <SelectedResults key={month.id} month={month} read={read} />;
  return (
    <UiV2Shell
      active="returns"
      busy={query.isFetching}
      loadMonthStatus={!query.isPending}
      workingStatus={workingMonth(read)}
      header={<h1>Портфель</h1>}
    >
      {query.isError ? (
        <UiV2WidgetState title="Не удалось загрузить месяцы" retry={() => void query.refetch()} />
      ) : !isQueryReady(query) ? (
        <UiV2Loading label="Проверяем отчётный месяц…" />
      ) : (
        <UiV2Notice
          title={params.has("month") ? "Закрытый отчёт не найден" : "Нет закрытых отчётов"}
        >
          <Link to="/v2/reports">Все месяцы →</Link>{" "}
          <Link to="/v2/returns?view=overview">Брокерские счета за всю историю →</Link>
        </UiV2Notice>
      )}
    </UiV2Shell>
  );
}
