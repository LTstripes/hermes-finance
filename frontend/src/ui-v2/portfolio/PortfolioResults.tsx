import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import {
  investmentResultsQuery,
  type InvestmentAssetClass,
  type InvestmentMonths,
  type InvestmentSelection,
} from "../../api/investmentResults";
import { listMonths } from "../../api/months";
import type { ReportingMonth } from "../../api/types";
import { queryKeys } from "../../queryClient";
import { sortReportingMonths } from "../monthSelection";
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
import { PortfolioTitle, selectedReport } from "./PortfolioTitle";
import { ResultChart } from "./ResultChart";
import { ResultFigures } from "./ResultFigures";
import { ResultInstruments } from "./ResultInstruments";

const periods: InvestmentMonths[] = [1, 3, 12];
function SelectedResults({ month, reports }: { month: ReportingMonth; reports: ReportingMonth[] }) {
  const [params, setParams] = useSearchParams();
  const { hash } = useLocation();
  const months = periods.find((value) => String(value) === (params.get("months") ?? "12"));
  const account = params.get("account") ?? "";
  const kind = params.get("asset_class");
  const asset = (Object.keys(classNames) as InvestmentAssetClass[]).find((value) => value === kind);
  const invalid =
    !months ||
    (kind != null && !asset) ||
    ["account", "asset_class", "months", "instrument", "view"].some(
      (key) => params.getAll(key).length > 1,
    );
  const base: InvestmentSelection = {
    reportingMonthId: month.id,
    months: months === 3 ? [3] : [1, 12],
  };
  const options = investmentResultsQuery(base);
  const unfiltered = useQuery({ ...options, enabled: !invalid });
  const stale = useReturnsInvalidated(options.queryKey);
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
  const validAccount = !account || available?.accounts?.some((a) => a.id === account);
  const detail = investmentResultsQuery(selection);
  const query = useQuery({ ...detail, enabled: filtered && !!available && validAccount });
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
  // BrowserRouter can still be rendering the first selection when the next control
  // fires. Compose changes from that same render, then let Back own the next URL.
  const pending = useRef<{ from: URLSearchParams; to: URLSearchParams } | null>(null);
  const change = (values: Record<string, string | null>, replace = true) => {
    const next = new URLSearchParams(
      pending.current?.from === params ? pending.current.to : params,
    );
    next.set("view", "results");
    next.set("month", String(month.id));
    for (const [name, value] of Object.entries(values))
      if (value) next.set(name, value);
      else next.delete(name);
    pending.current = { from: params, to: next };
    setParams(next, { replace, preventScrollReset: true });
  };
  const update = (name: string, value: string) =>
    change({ [name]: value, instrument: null }, false);
  return (
    <UiV2Shell
      active="returns"
      busy={busy}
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
              {account && !validAccount && <option value={account}>Счёт недоступен</option>}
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
                  selection={selection}
                  month={month}
                  reports={reports}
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

export default function PortfolioResults() {
  const [params] = useSearchParams();
  const query = useQuery({
    queryKey: queryKeys.months,
    queryFn: ({ signal }) => listMonths(signal),
  });
  const reports = sortReportingMonths(query.data ?? []);
  const month = selectedReport(reports, params);
  if (month && !query.isError)
    return <SelectedResults key={month.id} month={month} reports={reports} />;
  return (
    <UiV2Shell active="returns" busy={query.isFetching} header={<h1>Портфель</h1>}>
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
