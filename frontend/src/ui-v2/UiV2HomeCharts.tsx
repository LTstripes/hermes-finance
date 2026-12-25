import type { ReactElement } from "react";
import { Link } from "react-router";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ReferenceLine,
  XAxis,
  YAxis,
} from "recharts";

import { ChartSelection } from "../components/charts/ChartSelection";
import { CssResponsiveContainer as ResponsiveContainer } from "../components/charts/CssResponsiveContainer";
import type { TotalIncomePoint } from "../api/totalIncome";
import type { MoneyValue } from "../api/types";
import { moneyToChartNumber } from "../lib/money";
import { moneyText, moneyWholeText } from "./valueFormat";
import { formatMoney, formatMonth, shortMonthLabel } from "../lib/format";
import { rubleAxisTick } from "./rubleAxis";
import styles from "./UiV2Home.module.css";

// Coordinates are lossy. Exact amounts and tooltip labels stay on the original DTO.
const C = {
  accent: "var(--accent)",
  ink: "var(--ink)",
  muted: "var(--muted)",
  faint: "var(--faint)",
  line2: "var(--line-2)",
  surface: "var(--surface)",
};

const TICK = { fontSize: 11, fill: C.muted };
const CHART_HEIGHT = 217;
const AXIS_HEIGHT = 30;
const compact = new Intl.NumberFormat("ru-RU", { notation: "compact", maximumFractionDigits: 2 });
const full = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

/** Short chart label: "5,2 млн", "128 тыс", "634". */
export function shortRub(value: number): string {
  return rubleAxisTick(value).replace(/\s?₽$/, "").replace("тыс.", "тыс");
}

// Three close capital snapshots may all round to the same compact tick, e.g. 2.8 million.
function capitalTicks(ticks: number[]) {
  const format =
    [shortRub, compact.format].find(
      (candidate) => new Set(ticks.map(candidate)).size === ticks.length,
    ) ?? full.format;
  const width = Math.max(58, ...ticks.map((value) => 12 + 6 * format(value).length));
  return { format, width };
}

export type CapitalChartPoint = {
  reportId?: number;
  partial?: boolean;
  key: string;
  label: string;
  fullLabel: string;
  amount: string | null;
  value: number | null;
};

/** A step of 1, 2 or 5 × 10^k, so compact tick labels stay exact. */
function niceStep(raw: number): number {
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  return (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 5 ? 5 : 10) * power;
}

/** Axis from the data (not from zero) unless asked, with four even steps. */
export function niceAxis(
  values: number[],
  extra: number | null,
  fromZero: boolean,
): { domain: [number, number]; ticks: number[] } {
  const all = extra === null ? values : [...values, extra];
  let lo = Math.min(...all);
  let hi = Math.max(...all);
  const span = hi - lo || Math.abs(hi) * 0.1 || 1;
  if (fromZero) {
    lo = Math.min(0, lo);
  } else {
    const bottom = lo - span * 0.35;
    lo = lo >= 0 && bottom < 0 ? 0 : bottom;
  }
  hi += span * 0.08;
  const step = Math.max(0.01, niceStep((hi - lo) / 4));
  const first = Math.floor(lo / step) * step;
  const last = Math.ceil(hi / step) * step;
  const ticks: number[] = [];
  for (let index = 0; index <= Math.round((last - first) / step); index++) {
    ticks.push(Number((first + index * step).toFixed(2)));
  }
  return { domain: [first, last], ticks };
}

export function CapitalAreaChart({
  data,
  goal,
  selected,
  onSelect,
}: {
  selected: number;
  onSelect: (report: number) => void;
  data: CapitalChartPoint[];
  goal: { value: number; label: string } | null;
}) {
  const values = data.flatMap((point) => (point.value === null ? [] : [point.value]));
  const top = values.length ? Math.max(...values) : 0;
  const bottom = values.length ? Math.min(...values) : 0;
  // A distant goal would flatten the line; it stays in the facts beside the chart.
  const showGoal = goal !== null && values.length > 0 && goal.value <= top * 1.5 && goal.value > 0;
  const axis = values.length
    ? niceAxis(values, showGoal ? goal.value : null, bottom <= 0)
    : { domain: [0, 1] as [number, number], ticks: [0, 1] };
  const domain = axis.domain;
  const ticks = capitalTicks(axis.ticks);

  function renderDot(
    active: number,
    props: { cx?: number; cy?: number; index?: number },
  ): ReactElement {
    const { cx, cy, index } = props;
    if (cx == null || cy == null || data[index ?? -1]?.value == null) {
      return <g key={`dot-${index}`} />;
    }
    const chosen = data[index ?? -1]?.reportId === selected;
    return (
      <g key={`dot-${index}`} data-chart-mark="" opacity={active < 0 || active === index ? 1 : 0.5}>
        {chosen && active < 0 && (
          <>
            <line
              x1={cx}
              x2={cx}
              y1={cy}
              y2={CHART_HEIGHT - AXIS_HEIGHT}
              stroke={C.accent}
              strokeDasharray="3 4"
              opacity={0.4}
            />
            <circle cx={cx} cy={cy} r={10} fill={C.accent} opacity={0.17} />
          </>
        )}
        <circle
          cx={cx}
          cy={cy}
          r={chosen ? 5 : 3}
          fill={chosen || active === index ? C.accent : C.surface}
          stroke={chosen ? C.surface : C.accent}
          strokeWidth={2}
        />
        {chosen ? (
          <text
            x={cx + (index === 0 ? 8 : -8)}
            y={cy - 12}
            textAnchor={index === 0 ? "start" : "end"}
            fill={C.ink}
            fontSize={12}
            fontWeight={600}
            className={styles.svgNum}
          >
            {ticks.format(data[index ?? -1].value ?? 0)}
          </text>
        ) : null}
      </g>
    );
  }

  return (
    <ChartSelection
      label="Динамика капитала"
      inset={{ left: ticks.width, right: 12, top: 18, bottom: AXIS_HEIGHT }}
      marks={data.map((point) => ({
        key: point.key,
        label: point.fullLabel,
        content: (
          <>
            <span>
              {point.fullLabel}
              {point.partial && " · частично"}
            </span>
            <strong className="money">
              {point.amount === null ? "Нет данных" : formatMoney(point.amount)}
            </strong>
          </>
        ),
      }))}
      onSelect={(index) => {
        const id = data[index]?.reportId;
        if (id) onSelect(id);
      }}
    >
      {(active) => (
        <ResponsiveContainer height={CHART_HEIGHT}>
          <AreaChart
            accessibilityLayer={false}
            data={data}
            margin={{ bottom: 0, left: 0, right: 12, top: 18 }}
          >
            <defs>
              <linearGradient id="home-capital-fill" x1="0" x2="0" y1="0" y2="1">
                <stop offset="0%" stopColor={C.accent} stopOpacity={0.18} />
                <stop offset="100%" stopColor={C.accent} stopOpacity={0} />
              </linearGradient>
            </defs>
            <CartesianGrid stroke={C.line2} vertical={false} />
            <XAxis
              axisLine={false}
              dataKey="label"
              interval="preserveStartEnd"
              tick={TICK}
              tickLine={false}
              tickMargin={8}
            />
            <YAxis
              allowDataOverflow={false}
              axisLine={false}
              domain={domain}
              tick={TICK}
              tickFormatter={ticks.format}
              tickLine={false}
              ticks={axis.ticks}
              width={ticks.width}
            />

            {showGoal ? (
              <ReferenceLine
                ifOverflow="extendDomain"
                label={{
                  value: goal.label,
                  position: "insideTopLeft",
                  fill: C.muted,
                  fontSize: 11,
                }}
                stroke={C.faint}
                strokeDasharray="5 5"
                strokeWidth={1.5}
                y={goal.value}
              />
            ) : null}
            <Area
              activeDot={{ r: 5, fill: C.accent, stroke: C.surface, strokeWidth: 2 }}
              baseValue={domain[0]}
              connectNulls={false}
              dataKey="value"
              dot={(props) => renderDot(active, props)}
              fill="url(#home-capital-fill)"
              isAnimationActive={false}
              stroke={C.accent}
              strokeLinejoin="round"
              strokeWidth={2.5}
              type="linear"
            />
          </AreaChart>
        </ResponsiveContainer>
      )}
    </ChartSelection>
  );
}

const layers = [
  ["salary_actual", "Зарплата", "var(--c-bond)"],
  ["bonus_net", "Премия", "var(--c-dep)"],
  ["passive_actual", "Пассивный доход", "var(--pos)"],
] as const;

function geometry(value: MoneyValue | null) {
  return value == null ? null : moneyToChartNumber(value.amount);
}

export function IncomeBarsChart({
  points,
  passive,
  average,
  coverage,
  label,
}: {
  points: TotalIncomePoint[];
  passive: boolean;
  average: MoneyValue | null;
  coverage: number;
  label: string;
}) {
  const visible = passive ? layers.slice(2) : layers;
  const data = points.map((point) => ({
    id: point.reporting_month_id,
    label: shortMonthLabel(point.year, point.month, false),
    salary_actual: geometry(point.salary_actual),
    bonus_net: geometry(point.bonus_net),
    passive_actual: geometry(point.passive_actual),
  }));
  const mean = geometry(average);
  return (
    <>
      <ChartSelection
        label={label}
        columns
        wide={!passive}
        inset={{ left: 58, right: 12, top: 18, bottom: AXIS_HEIGHT }}
        marks={points.map((point) => {
          const month = formatMonth(point.year, point.month);
          const content = (
            <>
              <b>{month}</b>
              <strong className="money">
                {moneyText(passive ? point.passive_actual : point.total_actual, "Данные неполные")}
              </strong>
              {!passive &&
                visible.map(([key, title]) => (
                  <span key={key}>
                    {title} <b className="money">{moneyText(point[key], "нет данных")}</b>
                  </span>
                ))}
            </>
          );
          return {
            key: point.reporting_month_id,
            label: month,
            content,
            detail: (
              <>
                {content}
                <Link to={`/v2/income?month=${point.reporting_month_id}`}>
                  Источники дохода за месяц →
                </Link>
              </>
            ),
          };
        })}
      >
        {(active) => (
          <ResponsiveContainer height={CHART_HEIGHT}>
            <BarChart
              data={data}
              accessibilityLayer={false}
              stackOffset="sign"
              margin={{ bottom: 0, left: 0, right: 12, top: 18 }}
            >
              <CartesianGrid stroke={C.line2} vertical={false} />
              <XAxis
                axisLine={false}
                dataKey="label"
                interval="preserveStartEnd"
                tick={TICK}
                tickLine={false}
                tickMargin={8}
              />
              <YAxis
                axisLine={false}
                domain={["auto", "auto"]}
                tick={TICK}
                tickFormatter={shortRub}
                tickLine={false}
                width={58}
              />
              <ReferenceLine stroke={C.faint} y={0} ifOverflow="extendDomain" />
              {visible.map(([key, , color]) => (
                <Bar
                  key={key}
                  dataKey={key}
                  stackId="cash"
                  fill={color}
                  maxBarSize={48}
                  isAnimationActive={false}
                >
                  {points.map((point, index) => (
                    <Cell
                      key={point.reporting_month_id}
                      opacity={active < 0 || active === index ? 1 : 0.5}
                    />
                  ))}
                </Bar>
              ))}
              {mean !== null && (
                <ReferenceLine
                  y={mean}
                  stroke="var(--fc)"
                  ifOverflow="extendDomain"
                  strokeDasharray="6 5"
                  strokeWidth={1.5}
                />
              )}
            </BarChart>
          </ResponsiveContainer>
        )}
      </ChartSelection>
      <div className={styles.legend}>
        {visible.map(([key, title, color]) => (
          <span key={key}>
            <i style={{ background: color }} />
            {title}
          </span>
        ))}
        {average && (
          <span title={moneyText(average)}>
            <i className={styles.legendDash} />
            Среднее за {coverage} из 12 мес. · {moneyWholeText(average)}
          </span>
        )}
      </div>
    </>
  );
}
