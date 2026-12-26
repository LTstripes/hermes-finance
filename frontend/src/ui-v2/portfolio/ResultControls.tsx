import { useLayoutEffect, useRef } from "react";
import { useNavigationType } from "react-router";
import { Segmented } from "../SelectionIndicator";
import sheet from "../ReportSheet.module.css";
import styles from "./Portfolio.module.css";
import { orderParams, orders, type ResultOrder, type selectResults } from "./resultTable";

export function ResultControls({
  table,
  change,
  searching,
}: {
  table: ReturnType<typeof selectResults>;
  change: (values: Record<string, string | null>) => void;
  searching: boolean;
}) {
  const update = (values: Record<string, string | null>) => change({ page: null, ...values });
  const { page, pages, start, total, ascending } = table;
  const input = useRef<HTMLInputElement>(null);
  const navigation = useNavigationType();
  // Router transitions can lag behind typing. Only sync the native input on reset or Back.
  useLayoutEffect(() => {
    const field = input.current;
    if (field && (navigation === "POP" || field !== document.activeElement))
      field.value = table.query;
  }, [navigation, table.query]);
  return (
    <>
      <div className={sheet.sectionHead}>
        <h2>Активы и выплаты</h2>
        <div className={styles.toolbar}>
          <input
            type="search"
            aria-label="Поиск по названию, тикеру или ISIN"
            placeholder="Название, тикер или ISIN"
            ref={input}
            defaultValue={table.query}
            onChange={(event) => update({ q: event.target.value })}
          />
          <select
            value={table.order}
            aria-label="Сортировать по"
            onChange={({ target }) => change(orderParams(target.value as ResultOrder))}
          >
            {Object.entries(orders).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn--sm"
            aria-label="Изменить направление сортировки"
            title={ascending ? "По возрастанию" : "По убыванию"}
            onClick={() => update({ asc: ascending ? null : "1" })}
          >
            {ascending ? "↑" : "↓"}
          </button>
        </div>
      </div>
      <div className={styles.footer}>
        <Segmented aria-label="Результат по знаку и статусу" className={styles.filters}>
          {table.counts.map(({ key, label, count }) => (
            <button
              key={key}
              type="button"
              aria-pressed={table.filter === key}
              title={
                key === "closed"
                  ? "Позиция закрыта на всех счетах"
                  : key === "archived"
                    ? "На обеих границах периода позиции не было, за период не было операций и выплат"
                    : undefined
              }
              onClick={() => update({ filter: key === "all" ? null : key })}
            >
              {label} <span>{searching ? "…" : count}</span>
            </button>
          ))}
        </Segmented>
        {!searching && pages > 1 && (
          <nav className={styles.toolbar} aria-label="Страницы инструментов">
            <button
              type="button"
              className="btn btn--sm"
              aria-label="Предыдущая страница"
              disabled={page === 1}
              onClick={() => change({ page: page === 2 ? null : String(page - 1) })}
            >
              ←
            </button>
            <span aria-live="polite">
              {start + 1}–{start + table.visible.length} из {total}
            </span>
            <button
              type="button"
              className="btn btn--sm"
              aria-label="Следующая страница"
              disabled={page === pages}
              onClick={() => change({ page: String(page + 1) })}
            >
              →
            </button>
          </nav>
        )}
      </div>
    </>
  );
}
