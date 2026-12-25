import { useMemo, useState } from "react";
import { ChartSelection } from "./ChartSelection";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  Rectangle,
  CartesianGrid,
  Legend,
  Line,
  ReferenceLine,
  XAxis,
  YAxis,
} from "recharts";

import { CssResponsiveContainer as ResponsiveContainer } from "./CssResponsiveContainer";
import type { CapitalCompositionPoint } from "../../api/types";
import { PortfolioCoverageNote } from "../PortfolioCoverageNote";
import { axisMoney } from "../../lib/chartData";
import { formatMoney, formatPercent } from "../../lib/format";
import {
  buildCapitalCompositionSeries,
  type CapitalCompositionDatum,
} from "../../lib/capitalComposition";
import { classMeta } from "../../ui-v2/assetClasses";
import { EmptyState } from "../ui";

export type CapitalCompositionMode = "amount" | "share";

const INK = "var(--ink)";

const SHORT_MONTHS = [
  "янв",
  "фев",
  "мар",
  "апр",
  "май",
  "июн",
  "июл",
  "авг",
  "сен",
  "окт",
  "ноя",
  "дек",
];

function metaFor(assetClass: string, _index: number, classColors?: Record<string, string>) {
  const meta = classMeta(assetClass);
  return { label: meta.label, color: classColors?.[assetClass] ?? meta.color };
}

function axisPercent(value: number) {
  return formatPercent(String(Math.round(value)), { digits: 1 });
}

function compositionColumns(
  assetClasses: string[],
  mode: CapitalCompositionMode,
  classColors?: Record<string, string>,
) {
  const valueFor = (amount: string | null, share: string | null) =>
    mode === "amount" ? formatMoney(amount) : formatPercent(share);
  return [
    ...assetClasses.map((assetClass, index) => ({
      ...metaFor(assetClass, index, classColors),
      value: (datum: CapitalCompositionDatum) =>
        valueFor(datum.amounts[assetClass], datum.shares[assetClass]),
    })),
    {
      label: "Всего активов",
      color: null,
      value: (datum: CapitalCompositionDatum) => valueFor(datum.totalAmount, datum.totalShare),
    },
    {
      label: "Капитал нетто",
      color: null,
      value: (datum: CapitalCompositionDatum) => valueFor(datum.netAmount, datum.netShare),
    },
    {
      label: "Включённые долги",
      color: null,
      value: (datum: CapitalCompositionDatum) => formatMoney(datum.debtsAmount),
    },
  ];
}

function CompositionTable({
  series,
  columns,
  mode,
  points,
}: {
  series: CapitalCompositionDatum[];
  columns: ReturnType<typeof compositionColumns>;
  mode: CapitalCompositionMode;
  points: CapitalCompositionPoint[];
}) {
  const [open, setOpen] = useState(false);
  const coverage = new Map(
    points.map((point) => [point.reporting_month_id, point.portfolio_source_coverage]),
  );
  const title = mode === "amount" ? "Состав по месяцам, ₽" : "Доли активов, % · долги, ₽";
  return (
    <details
      className="composition-history"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>Таблица по месяцам</summary>
      {open ? (
        <section
          className="composition-history__scroll"
          // biome-ignore lint/a11y/noNoninteractiveTabindex: Keyboard users must be able to scroll the monthly values.
          tabIndex={0}
          aria-label={title}
        >
          <table aria-label={title}>
            <thead>
              <tr>
                <th scope="col">Месяц</th>
                {columns.map(({ label }) => (
                  <th key={label} scope="col">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {series.map((datum) =>
                datum.isGap ? (
                  <tr key={datum.key}>
                    <th scope="row">Пропуск</th>
                    <td colSpan={columns.length}>Нет данных</td>
                  </tr>
                ) : (
                  <tr key={datum.key}>
                    <th scope="row">
                      {datum.label}
                      <PortfolioCoverageNote
                        month={datum}
                        coverage={
                          datum.reportingMonthId === null
                            ? undefined
                            : coverage.get(datum.reportingMonthId)
                        }
                      />
                    </th>
                    {columns.map(({ label, value }) => (
                      <td key={label}>{value(datum)}</td>
                    ))}
                  </tr>
                ),
              )}
            </tbody>
          </table>
        </section>
      ) : null}
    </details>
  );
}

export function CapitalCompositionTooltip({
  active,
  payload,
  assetClasses,
  classColors,
  mode,
  points,
}: {
  active: boolean;
  payload?: { payload: CapitalCompositionDatum }[];
  assetClasses: string[];
  classColors?: Record<string, string>;
  mode: CapitalCompositionMode;
  points?: CapitalCompositionPoint[];
}) {
  const datum = (payload?.[0]?.payload ?? undefined) as CapitalCompositionDatum | undefined;
  if (!active || !datum || datum.isGap) return null;

  const columns = compositionColumns(assetClasses, mode, classColors);
  const point = points?.find((point) => point.reporting_month_id === datum.reportingMonthId);
  return (
    <div className="chart-tooltip composition-tooltip" role="status">
      <strong>{datum.label}</strong>
      <div className="composition-tooltip__breakdown">
        {columns.map(({ label, color, value }) => (
          <div className="composition-tooltip__row" key={label}>
            <span>
              {color ? <i aria-hidden="true" style={{ background: color }} /> : null}
              {label}
            </span>
            <strong>{value(datum)}</strong>
          </div>
        ))}
      </div>
      <PortfolioCoverageNote coverage={point?.portfolio_source_coverage} month={point} />
    </div>
  );
}

export function CapitalCompositionChart({
  assetClasses,
  classColors,
  highlightMonthId,
  mode,
  points,
  height = 360,
  showTable = false,
  columns = false,
}: {
  assetClasses: string[];
  height?: number;
  showTable?: boolean;
  columns?: boolean;
  /** Optional presentation-only palette override; v1 keeps its own colours. */
  classColors?: Record<string, string>;
  /**
   * Presentation-only marker for one already-rendered closed report. It never
   * changes the series, the ordering or any value; a gap can never be marked.
   */
  highlightMonthId?: number;
  mode: CapitalCompositionMode;
  points: CapitalCompositionPoint[];
}) {
  const series = useMemo(
    () => buildCapitalCompositionSeries(points, assetClasses),
    [assetClasses, points],
  );

  if (series.length === 0) {
    return (
      <EmptyState
        description="График появится после закрытия первого месяца. Черновики не входят в историческую динамику."
        title="Нет закрытых месяцев"
      />
    );
  }

  const chartData = series.map((datum) => ({
    ...datum,
    ...Object.fromEntries(
      assetClasses.map((assetClass) => [
        assetClass,
        mode === "amount"
          ? datum.amountCoordinates[assetClass]
          : datum.shareCoordinates[assetClass],
      ]),
    ),
    total:
      mode === "amount"
        ? datum.totalCoordinate
        : datum.totalShare == null
          ? null
          : Number(datum.totalShare),
    net:
      mode === "amount"
        ? datum.netCoordinate
        : datum.netShare == null
          ? null
          : Number(datum.netShare),
  }));
  const hasGap = series.some((datum) => datum.isGap);
  // One month format with the Home chart: "апр 2031" (#1079).
  const labelByKey = new Map(
    series.map((datum) => [
      datum.key,
      datum.isGap ? "" : `${SHORT_MONTHS[datum.month - 1] ?? ""} ${datum.year}`.trim(),
    ]),
  );
  const highlightKey =
    highlightMonthId == null
      ? null
      : (series.find((datum) => datum.reportingMonthId === highlightMonthId)?.key ?? null);

  const Chart = columns ? BarChart : AreaChart;
  return (
    <section
      aria-label="Состав ликвидных активов по закрытым месяцам"
      className="capital-composition-chart"
      data-highlight-key={highlightKey ?? undefined}
    >
      <ChartSelection
        columns={columns}
        label="Состав по месяцам"
        wide
        inset={{ left: 92, right: 42, top: 16, bottom: 58 }}
        marks={series.map((datum) => ({
          key: datum.key,
          label: datum.isGap ? "Пропуск" : datum.label,
          content: datum.isGap ? (
            "Нет данных"
          ) : (
            <>
              <strong>{datum.label}</strong>
              Капитал нетто ·{" "}
              {mode === "amount" ? formatMoney(datum.netAmount) : formatPercent(datum.netShare)}
              {points.find((point) => point.reporting_month_id === datum.reportingMonthId)
                ?.portfolio_source_coverage?.status === "partial" && " · частично"}
            </>
          ),
          detail: datum.isGap ? (
            "Нет данных"
          ) : (
            <CapitalCompositionTooltip
              active
              payload={[{ payload: datum }]}
              assetClasses={assetClasses}
              classColors={classColors}
              mode={mode}
              points={points}
            />
          ),
        }))}
      >
        {(active) => (
          <ResponsiveContainer height={height}>
            <Chart
              accessibilityLayer={false}
              title="Состав по месяцам. Перемещайтесь стрелками влево и вправо."
              data={chartData}
              margin={{ bottom: 4, left: 8, right: 42, top: 16 }}
            >
              <CartesianGrid stroke="var(--line-soft)" strokeDasharray="3 3" vertical={false} />
              <XAxis
                axisLine={false}
                dataKey="key"
                interval="preserveStartEnd"
                minTickGap={22}
                height={40}
                tickMargin={8}
                tickFormatter={(key: string) => labelByKey.get(key) ?? ""}
                tickLine={false}
              />
              <YAxis
                axisLine={false}
                domain={mode === "share" ? [0, "auto"] : ["auto", "auto"]}
                tickFormatter={mode === "amount" ? (value) => `${axisMoney(value)} ₽` : axisPercent}
                tickLine={false}
                width={84}
                tickMargin={8}
              />
              <Legend
                itemSorter={null}
                formatter={(value) => (
                  <span className="capital-composition-chart__legend">{value}</span>
                )}
              />
              {assetClasses.map((assetClass, index) =>
                columns ? (
                  <Bar
                    key={assetClass}
                    dataKey={assetClass}
                    name={classMeta(assetClass).label}
                    isAnimationActive={false}
                    fill={metaFor(assetClass, index, classColors).color}
                    stackId="assets"
                    shape={(props) => (
                      <Rectangle
                        {...props}
                        data-chart-mark=""
                        opacity={
                          (active < 0 ? props.index === series.length - 1 : props.index === active)
                            ? 1
                            : 0.78
                        }
                      />
                    )}
                  />
                ) : (
                  <Area
                    dataKey={assetClass}
                    fill={metaFor(assetClass, index, classColors).color}
                    fillOpacity={0.82}
                    isAnimationActive={false}
                    key={assetClass}
                    name={classMeta(assetClass).label}
                    stackId="assets"
                    stroke={metaFor(assetClass, index, classColors).color}
                    type="linear"
                  />
                ),
              )}
              {!columns && (
                <>
                  <Line
                    connectNulls={false}
                    dataKey="total"
                    dot={false}
                    isAnimationActive={false}
                    name="Всего активов"
                    stroke={INK}
                    strokeDasharray="5 4"
                    strokeWidth={2}
                    type="linear"
                  />
                  <Line
                    connectNulls={false}
                    dataKey="net"
                    dot={({ cx, cy, index }) =>
                      cx == null || cy == null || series[index]?.netAmount == null ? (
                        <g key={index} />
                      ) : (
                        <circle
                          key={index}
                          data-chart-mark=""
                          opacity={active < 0 || active === index ? 1 : 0.5}
                          cx={cx}
                          cy={cy}
                          fill={active === index ? INK : "var(--surface)"}
                          r={3}
                          stroke={INK}
                          strokeWidth={2}
                        />
                      )
                    }
                    isAnimationActive={false}
                    name="Капитал нетто"
                    stroke={INK}
                    strokeWidth={2}
                    type="linear"
                  />
                </>
              )}
              {highlightKey ? (
                <ReferenceLine
                  className="capital-composition-chart__highlight"
                  ifOverflow="extendDomain"
                  label={{
                    fill: "var(--accent)",
                    fontSize: 11,
                    position: "insideTopRight",
                    value: "Этот отчёт",
                  }}
                  stroke="var(--accent)"
                  strokeDasharray="4 3"
                  strokeWidth={2}
                  x={highlightKey}
                />
              ) : null}
            </Chart>
          </ResponsiveContainer>
        )}
      </ChartSelection>
      {(!columns || hasGap) && (
        <div className="capital-composition-chart__summary">
          {!columns && (
            <span>
              Стек показывает ликвидные активы. Линия «Капитал нетто» учитывает включённые долги.
            </span>
          )}
          {hasGap ? (
            <span>
              Пропуски означают неизвестную историю — данные между месяцами не интерполируются.
            </span>
          ) : null}
        </div>
      )}
      {showTable ? (
        <CompositionTable
          series={series}
          columns={compositionColumns(assetClasses, mode, classColors)}
          mode={mode}
          points={points}
        />
      ) : null}
    </section>
  );
}
