import { useQuery } from "@tanstack/react-query";
import {
  type InvestmentSelection,
  type InvestmentWindow,
  monthlyResultsQuery,
} from "../../api/investmentResults";
import type { ReportingMonth } from "../../api/types";
import { ChartSelection } from "../../components/charts/ChartSelection";
import { formatMonth, shortMonthLabel } from "../../lib/format";
import { reportIndex } from "../monthSelection";
import sheet from "../ReportSheet.module.css";
import { useReturnsInvalidated } from "../returns/useReturnsInvalidated";
import { rubleAxisTick } from "../rubleAxis";
import { UiV2Loading, UiV2WidgetState } from "../UiV2StateBlocks";
import { amountNote, amountText, resultLabel } from "./investmentPresentation";
import styles from "./Portfolio.module.css";
import { ResultComparison } from "./ResultComparison";

export function useResultSeries(
  selection: InvestmentSelection,
  month: ReportingMonth,
  reports: ReportingMonth[],
  enabled: boolean,
) {
  const length = selection.months?.[0] ?? 0;
  const months = Array.from({ length }, (_, index) => {
    const date = new Date(Date.UTC(month.year, month.month - length + index, 1));
    const year = date.getUTCFullYear();
    const n = date.getUTCMonth() + 1;
    const report = reports.find(
      (it) => it.status === "closed" && reportIndex(it) === year * 12 + n,
    );
    return { year, n, report, label: formatMonth(year, n) };
  });
  // A window is not the sum of its calendar bars. Never substitute a neighbouring report.
  const closed = months.flatMap(({ report }) => (report ? [report] : []));
  // Only the unfiltered 1+12 detail already supplies the last monthly bar.
  const includesCurrent = length === 12 && !selection.scopes && !selection.assetClasses;
  const requested = closed.filter((report) => !includesCurrent || report.id !== month.id);
  const options = monthlyResultsQuery(requested, selection);
  const query = useQuery({ ...options, enabled: enabled && length > 1 && options.enabled });
  const stale = useReturnsInvalidated(options.queryKey);
  return { months, closed, requested, query, stale, month };
}

export function ResultChart({
  series,
  window,
  current,
}: {
  series: ReturnType<typeof useResultSeries>;
  window: InvestmentWindow;
  current?: InvestmentWindow;
}) {
  const { months, closed, requested, query, stale, month } = series;
  if (requested.length && (query.isPending || query.isFetching))
    return <UiV2Loading label="Загружаем результат по месяцам…" />;
  if (requested.length && (query.isError || stale))
    return (
      <UiV2WidgetState
        title="Не удалось загрузить результат по месяцам"
        retry={() => void query.refetch()}
      />
    );
  const bars = months.map(({ year, n, label, report }) => {
    const item = !report
      ? null
      : current && report.id === month.id
        ? current
        : (query.data?.[requested.indexOf(report)] ?? null);
    const result = item?.totals.result;
    const reason = !report ? "Нет закрытого отчёта" : "Нет данных";
    const value = result?.known_kopecks == null ? null : Number(result.known_kopecks) / 100;
    const caption =
      value == null
        ? reason
        : [amountText(result, true, true), amountNote(result)].filter(Boolean).join(" · ");
    return { year, n, label, value, caption, result, item };
  });
  const values = bars.flatMap((bar) => (bar.value == null ? [] : [bar.value]));
  const high = Math.max(0, ...values),
    low = Math.min(0, ...values);
  const y = (v: number) => (high === low ? 50 : ((high - v) * 100) / (high - low));
  const zero = y(0);
  const ticks = (values.length ? [high, high / 2, 0, low / 2, low] : []).filter(
    (v, i) => i === 2 || Math.abs(y(v) - zero) >= (i === 0 || i === 4 ? 15 : 16),
  );
  return (
    <div className={styles.chart}>
      <div className={sheet.sectionHead}>
        <h2>Результат по месяцам</h2>
        <span className={sheet.muted}>
          {bars[0].label} — {bars.at(-1)?.label}
        </span>
      </div>
      <ChartSelection
        label="Результат по месяцам"
        columns
        inset={{ left: 72, right: 0, bottom: 28, top: 15 }}
        marks={bars.map(({ label, caption, item }) => ({
          key: label,
          label: `${label} · ${caption}`,
          content: (
            <>
              <strong>{label}</strong>
              {caption}
            </>
          ),
          detail: (
            <div className={styles.lines}>
              <strong>{label}</strong>
              <p>
                {item ? resultLabel(item.totals, "Результат") : "Результат"} {caption}
              </p>
              {item && (
                <>
                  <p>Выплаты {amountText(item.totals.payouts, false, true)}</p>
                  {item.totals.price_change.coverage !== "not_applicable" && (
                    <p>
                      {item.totals.price_change.known_kopecks == null ? (
                        "Нет оценки изменения цены"
                      ) : (
                        <>Изменение цены {amountText(item.totals.price_change, true, true)}</>
                      )}
                    </p>
                  )}
                </>
              )}
            </div>
          ),
        }))}
      >
        {(active) => (
          <div className={styles.plot} aria-hidden="true">
            {ticks.map((v) => (
              <span key={v} className={styles.tick} style={{ top: `${y(v)}%` }}>
                <span>{rubleAxisTick(v)}</span>
              </span>
            ))}
            {bars.map((bar, i) => (
              <div key={bar.label} className={styles.bar}>
                {bar.value == null ? (
                  <span className={styles.gap} style={{ top: `${zero}%` }}>
                    —
                  </span>
                ) : (
                  <i
                    data-chart-mark=""
                    data-partial={bar.result?.coverage === "partial"}
                    style={{
                      top: `${Math.min(zero, y(bar.value))}%`,
                      height: `${Math.abs(y(bar.value) - zero)}%`,
                      opacity: (active < 0 ? i === bars.length - 1 : active === i) ? 1 : 0.6,
                      backgroundColor:
                        bar.value === 0
                          ? "var(--muted)"
                          : bar.value < 0
                            ? "var(--neg)"
                            : "var(--pos)",
                    }}
                  />
                )}
                <span>{shortMonthLabel(bar.year, bar.n, false)}</span>
              </div>
            ))}
          </div>
        )}
      </ChartSelection>
      {bars.filter((bar) => bar.item).length === closed.length && (
        <ResultComparison window={window} bars={bars} />
      )}
      {bars.some((bar) => bar.value == null || bar.result?.coverage === "partial") && (
        <small className={sheet.muted}>
          {bars.some((bar) => bar.value == null) && "Прочерк — нет данных за месяц. "}
          {bars.some((bar) => bar.result?.coverage === "partial") && "Штриховка — известная часть."}
        </small>
      )}
    </div>
  );
}
