import type { ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, XAxis, YAxis } from "recharts";
import { ChartSelection } from "../components/charts/ChartSelection";
import { CssResponsiveContainer } from "../components/charts/CssResponsiveContainer";
import { rubleAxisTick } from "./rubleAxis";
import { formatPercent } from "../lib/format";
import styles from "./UiV2Income.module.css";

export type IncomeColumn = {
  key: string;
  label: string;
  tick: string;
  values: (string | null)[];
  content: ReactNode;
  detail?: ReactNode;
};

const tick = { fill: "var(--muted)", fontSize: "var(--t-xs)" };

/** Only chart coordinates are numeric. The labels and tooltip keep the source precision. */
export function IncomeColumns({
  label,
  columns,
  layers,
  reference,
  projection,
  percent,
  selected,
  onSelect,
  grouped = false,
}: {
  label: string;
  columns: IncomeColumn[];
  layers: readonly (readonly [string, string])[];
  reference?: string | null;
  projection?: string | null;
  percent?: boolean;
  selected?: string;
  onSelect?: (index: number) => void;
  grouped?: boolean;
}) {
  const rows = columns.map((point) => ({
    label: point.tick,
    values: point.values.map((value) => (value == null ? null : Number(value))),
  }));
  return (
    <>
      <ChartSelection
        columns
        wide
        label={label}
        marks={columns}
        onSelect={onSelect}
        inset={{ left: 74, right: 8, top: 12, bottom: 30 }}
      >
        {(active) => (
          <CssResponsiveContainer height={222}>
            <BarChart
              data={rows}
              stackOffset="sign"
              accessibilityLayer={false}
              margin={{ top: 12, right: 8, bottom: 0, left: 0 }}
            >
              <CartesianGrid vertical={false} stroke="var(--line-2)" />
              <XAxis
                dataKey="label"
                tick={tick}
                tickLine={false}
                axisLine={false}
                tickMargin={8}
                interval="preserveStartEnd"
              />
              <YAxis
                width={74}
                tick={tick}
                tickLine={false}
                axisLine={false}
                domain={["auto", "auto"]}
                tickFormatter={percent ? (value: number) => `${value}%` : rubleAxisTick}
              />
              <ReferenceLine y={0} stroke="var(--faint)" ifOverflow="extendDomain" />
              {layers.map(([name, color], i) => (
                <Bar
                  dataKey={`values.${i}`}
                  key={name}
                  fill={color}
                  stackId={grouped ? undefined : "income"}
                  isAnimationActive={false}
                  maxBarSize={54}
                >
                  {columns.map((point, index) => (
                    <Cell
                      key={point.key}
                      opacity={
                        active === index
                          ? 1
                          : active >= 0
                            ? 0.48
                            : point.key === selected
                              ? 1
                              : 0.82
                      }
                    />
                  ))}
                </Bar>
              ))}
              {reference != null && (
                <ReferenceLine
                  y={Number(reference)}
                  stroke={percent ? "var(--accent)" : "var(--fc)"}
                  ifOverflow="extendDomain"
                  strokeWidth={1.5}
                  strokeDasharray={percent ? undefined : "5 4"}
                />
              )}
              {projection != null && (
                <ReferenceLine
                  y={Number(projection)}
                  stroke="var(--fc)"
                  ifOverflow="extendDomain"
                  strokeWidth={1.5}
                  strokeDasharray="5 4"
                />
              )}
            </BarChart>
          </CssResponsiveContainer>
        )}
      </ChartSelection>
      <div className={styles.legend}>
        {layers.map(([name, color]) => (
          <span key={name}>
            <i style={{ background: color }} />
            {name}
          </span>
        ))}
        {percent && reference != null && (
          <span>
            <i className={styles.averageLine} />В среднем · {formatPercent(reference)}
          </span>
        )}
        {projection != null && (
          <span>
            <i className={styles.forecastLine} />
            Прогноз · {formatPercent(projection)}
          </span>
        )}
      </div>
    </>
  );
}
