import { useState } from "react";
import { CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";
import type { SpendingHistoryItem, SpendingSource } from "../../api/spending";
import type { MoneyValue } from "../../api/types";
import { ChartSelection } from "../../components/charts/ChartSelection";
import { CssResponsiveContainer } from "../../components/charts/CssResponsiveContainer";
import { Table, Td, Th } from "../../components/ui";
import { formatMonthKey } from "../../lib/format";
import { rubleAxisTick } from "../rubleAxis";
import { ChartAmount, coverageLabel, Money, sourceLabels } from "./common";
import styles from "./Spending.module.css";

const colors = [
  "var(--accent)",
  "var(--c-comfort)",
  "var(--c-mandatory)",
  "var(--c-other)",
  "var(--ink)",
];
const zero: MoneyValue = { amount: "0.00", currency: "RUB" };

function amount(item: SpendingHistoryItem, id: number, source?: SpendingSource) {
  if (!item.loaded || !item.by_category) return null;
  const observed = item.by_category.find((category) => category.id === id);
  const value = source ? observed?.by_source[source] : observed?.amount;
  const missingSource =
    source === "alfa" || source === "sber_pdf"
      ? !(
          item.statement_coverage?.some(
            (account) => account.source === (source === "alfa" ? "alfa_csv" : "sber_pdf"),
          ) ??
          (source === "alfa" && item.has_statement)
        )
      : source && source !== "month_entries" && !item.has_manual;
  return value ?? (item.partial || missingSource ? null : zero);
}

export function CategoryTrendChart({
  items,
  selectMonth,
  source,
  initialCategory,
}: {
  items: SpendingHistoryItem[];
  selectMonth: (month: string) => void;
  source?: SpendingSource;
  initialCategory?: number;
}) {
  const names = new Map<number, string>();
  for (const item of items)
    for (const category of item.by_category ?? []) names.set(category.id, category.name);
  const categories = Array.from(names, ([id, name]) => ({ id, name })).sort((a, b) =>
    a.name.localeCompare(b.name, "ru"),
  );
  const [chosen, setChosen] = useState<number[] | null>(null);
  const selected =
    chosen ??
    (initialCategory && names.has(initialCategory)
      ? [initialCategory]
      : categories.slice(0, 4).map((category) => category.id));
  const visible = categories.filter((category) => selected.includes(category.id));
  if (!categories.length) return <p>За этот период нет доступных сумм по категориям.</p>;

  return (
    <div data-testid="spending-category-trends">
      {source && <p>Источник · {sourceLabels[source]}</p>}
      <fieldset className={styles.categoryChoices} aria-label="Категории на графике">
        {categories.map((category, index) => (
          <label key={category.id}>
            <input
              type="checkbox"
              checked={selected.includes(category.id)}
              onChange={(event) =>
                setChosen(
                  event.target.checked
                    ? [...selected, category.id]
                    : selected.filter((id) => id !== category.id),
                )
              }
            />
            <span
              aria-hidden="true"
              className={styles.swatch}
              style={{ background: colors[index % colors.length] }}
            />
            {category.name}
          </label>
        ))}
      </fieldset>
      {visible.length === 0 ? (
        <p>Выбери категории для сравнения.</p>
      ) : (
        <>
          <ChartSelection
            label="Расходы по категориям"
            inset={{ left: 64, right: 16, top: 12, bottom: 34 }}
            wide
            onSelect={(index) => selectMonth(items[index].month)}
            marks={items.map((item) => ({
              key: item.month,
              label: formatMonthKey(item.month),
              content: (
                <>
                  <strong>{formatMonthKey(item.month)}</strong>
                  {visible.slice(0, 5).map((category) => (
                    <ChartAmount
                      key={category.id}
                      label={category.name}
                      color={colors[categories.indexOf(category) % colors.length]}
                      value={amount(item, category.id, source)}
                    />
                  ))}
                  {visible.length > 5 && <div>Все категории в таблице ниже</div>}
                  {coverageLabel(item)}
                </>
              ),
            }))}
          >
            {(active) => (
              <CssResponsiveContainer height={270}>
                <LineChart
                  accessibilityLayer={false}
                  data={items}
                  margin={{ top: 12, right: 16, left: 0, bottom: 4 }}
                >
                  <CartesianGrid vertical={false} stroke="var(--line-2)" />
                  <XAxis
                    dataKey="month"
                    tickFormatter={(month) => formatMonthKey(month)}
                    interval="preserveStartEnd"
                    minTickGap={20}
                    tick={{ fontSize: 11 }}
                  />
                  <YAxis
                    width={64}
                    tickFormatter={rubleAxisTick}
                    domain={([min, max]) => [Math.min(0, min), Math.max(0, max)]}
                    tick={{ fontSize: 11 }}
                  />
                  {categories.map(
                    (category, index) =>
                      selected.includes(category.id) && (
                        <Line
                          key={category.id}
                          name={category.name}
                          stroke={colors[index % colors.length]}
                          strokeWidth={2}
                          strokeDasharray={index >= colors.length ? "5 3" : undefined}
                          connectNulls={false}
                          isAnimationActive={false}
                          dataKey={(item: SpendingHistoryItem) => {
                            const value = amount(item, category.id, source);
                            return value === null ? null : Number(value.amount);
                          }}
                          dot={({ cx, cy, payload }) =>
                            cx == null || cy == null || !amount(payload, category.id, source) ? (
                              <g key={payload.month} />
                            ) : (
                              <circle
                                key={payload.month}
                                data-chart-mark=""
                                opacity={
                                  active < 0 || items[active].month === payload.month ? 1 : 0.45
                                }
                                cx={cx}
                                cy={cy}
                                r={3}
                                stroke={colors[index % colors.length]}
                                fill={
                                  payload.partial ? "var(--surface)" : colors[index % colors.length]
                                }
                              />
                            )
                          }
                        />
                      ),
                  )}
                </LineChart>
              </CssResponsiveContainer>
            )}
          </ChartSelection>
          {items.some((item) => item.partial) && <p>Пустой кружок — сумма за часть месяца.</p>}
          <details>
            <summary>Таблица по категориям</summary>
            <div className={styles.categoryTable}>
              <Table>
                <thead>
                  <tr>
                    <Th>Месяц</Th>
                    {visible.map((category) => (
                      <Th key={category.id}>{category.name}</Th>
                    ))}
                    <Th>Данные</Th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((item) => (
                    <tr key={item.month}>
                      <Td>
                        <button
                          type="button"
                          className="btn btn--ghost"
                          onClick={() => selectMonth(item.month)}
                        >
                          {formatMonthKey(item.month)}
                        </button>
                      </Td>
                      {visible.map((category) => (
                        <Td numeric key={category.id}>
                          <Money value={amount(item, category.id, source)} />
                        </Td>
                      ))}
                      <Td>{coverageLabel(item)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </div>
          </details>
        </>
      )}
    </div>
  );
}
