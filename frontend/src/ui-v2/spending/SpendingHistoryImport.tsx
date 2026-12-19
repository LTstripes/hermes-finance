import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { spendingApi, type SpendingMonth, type StatementInspection } from "../../api/spending";
import { Button } from "../../components/ui";
import { formatMonthKey } from "../../lib/format";
import { MonthNavigationGuard } from "../MonthNavigationGuard";
import sheet from "../ReportSheet.module.css";
import { coverageLabel, importPath, monthPath, Section, validMonth } from "./common";
import styles from "./Spending.module.css";

const problems = {
  invalid_file: "Нужна выписка Альфа-Банка в CSV",
  empty: "Нет операций",
  multiple_months: "Операции за несколько месяцев",
  period_mismatch: "Период в имени не совпадает с операциями",
  too_large: "Файл слишком большой",
} satisfies Record<NonNullable<StatementInspection["problem"]>, string>;

const labels = {
  inspecting: "Определяем месяц…",
  failed: "Не удалось проверить файл",
  queued: "В очереди",
  active: "На проверке",
  saved: "Сохранено",
  skipped: "Пропущено",
  uncertain: "Сохранение не подтверждено",
};
type Result = "saved" | "skipped" | "uncertain";
type Row = {
  id: number;
  file: File;
  month?: string;
  rowCount?: number;
  status: keyof typeof labels;
  error?: string;
  exceptions?: number;
  coverage?: string;
};

export type HistoryStep = {
  id: number;
  file: File;
  blocked: boolean;
  setPending: (value: boolean) => void;
  finish: (status: Result, saved?: SpendingMonth) => void;
};

function revealRow(element: HTMLLIElement | null) {
  if (element?.parentElement) element.parentElement.scrollTop = element.offsetTop;
}

function conflict(row: Row, rows: Row[]) {
  return (
    row.month &&
    rows.some(
      (other) => other.id !== row.id && other.month === row.month && other.status !== "skipped",
    )
  );
}

// Keep the active draft mounted when an earlier conflict is resolved.
function schedule(rows: Row[]) {
  if (rows.some((row) => row.status === "inspecting")) return rows;
  rows.sort((a, b) => (a.month ?? "").localeCompare(b.month ?? ""));
  if (rows.some((row) => row.status === "active")) return rows;
  const next = rows.find((row) => row.status === "queued" && !conflict(row, rows));
  return rows.map((row) => (row === next ? { ...row, status: "active" as const } : row));
}

export function SpendingHistoryImport({
  files,
  reset,
  children,
}: {
  files: File[];
  reset: () => void;
  children: (month: string, step: HistoryStep) => ReactNode;
}) {
  const [rows, setRows] = useState<Row[]>(() =>
    files.map((file, id) => ({ file, id, status: "inspecting" })),
  );
  const [pending, setPending] = useState(false);
  const inspecting = rows.find((row) => row.status === "inspecting");
  const active = rows.find((row) => row.status === "active");
  const saved = rows.filter((row) => row.status === "saved");
  const latest = saved.at(-1)?.month;
  const dirty = Boolean(
    active ||
      inspecting ||
      rows.some((row) => row.status === "queued" || (row.status === "failed" && !row.error)),
  );

  const update = useCallback((id: number, change: Partial<Row>) => {
    setRows((current) =>
      schedule(current.map((row) => (row.id === id ? { ...row, ...change } : row))),
    );
  }, []);

  useEffect(() => {
    if (!inspecting) return;
    const controller = new AbortController();
    const { signal } = controller;
    async function inspect(row: Row) {
      try {
        const { month, problem, row_count } = await spendingApi.inspectStatement(row.file, signal);
        if (signal.aborted) return;
        if (problem || !month || !validMonth(month)) {
          update(row.id, {
            status: "failed",
            error: problem ? problems[problem] : "Проверь даты операций",
          });
        } else {
          update(row.id, { status: "queued", month, rowCount: row_count });
        }
      } catch {
        if (!signal.aborted) update(row.id, { status: "failed" });
      }
    }
    void inspect(inspecting);
    return () => controller.abort();
  }, [inspecting, update]);

  return (
    <>
      <MonthNavigationGuard
        pending={pending}
        dirty={dirty}
        discardTitle="Выйти из загрузки истории?"
        discardDescription="Список файлов и неприменённые решения будут потеряны. Сохранённые месяцы останутся в расходах."
        discardLabel="Выйти"
      />
      <Section
        title="История расходов"
        actions={
          <span role="status">
            Сохранено {saved.length} из {rows.length}
          </span>
        }
      >
        <ul className={styles.historyFiles}>
          {rows.map((row) => {
            const duplicate =
              (row.status === "queued" || row.status === "active") && conflict(row, rows);
            return (
              <li
                key={row.id}
                aria-current={row === active ? "step" : undefined}
                ref={row === active ? revealRow : undefined}
              >
                <span>{row.month && formatMonthKey(row.month)}</span>
                <span title={row.file.name}>
                  {row.file.name}
                  {duplicate && ` · строк: ${row.rowCount}`}
                </span>
                <span
                  className={
                    duplicate || row.status === "failed" || row.status === "uncertain"
                      ? styles.coverageWarning
                      : undefined
                  }
                >
                  <span>
                    {duplicate
                      ? "Несколько выписок за один месяц"
                      : (row.error ?? labels[row.status])}
                  </span>
                  {row.coverage && (
                    <>
                      {" "}
                      · <span className={sheet.muted}>{row.coverage}</span>
                    </>
                  )}
                </span>
                <div className={styles.actions}>
                  {row.status === "failed" && !row.error && (
                    <Button
                      variant="ghost"
                      disabled={pending || Boolean(inspecting)}
                      aria-label={`Повторить ${row.file.name}`}
                      onClick={() => update(row.id, { status: "inspecting" })}
                    >
                      Повторить
                    </Button>
                  )}
                  {(row.status === "queued" || row.status === "failed") && (
                    <Button
                      variant="ghost"
                      disabled={pending}
                      aria-label={`Убрать ${row.file.name}`}
                      onClick={() => {
                        if (rows.length === 1) reset();
                        else
                          setRows((current) =>
                            schedule(current.filter((item) => item.id !== row.id)),
                          );
                      }}
                    >
                      Убрать
                    </Button>
                  )}
                  {row.month && row.status === "saved" && (
                    <Link to={row.exceptions ? importPath(row.month, true) : monthPath(row.month)}>
                      {row.exceptions ? `Разобрать (${row.exceptions})` : "Открыть"}
                    </Link>
                  )}
                  {row.month && row.status === "uncertain" && (
                    <Link to={monthPath(row.month)}>Проверить месяц</Link>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
        {rows.some((row) => row.status === "queued" && conflict(row, rows)) && (
          <p className={sheet.muted}>
            Оставь по одной выписке за месяц. Остальные можно убрать из списка.
          </p>
        )}
        {!active && !inspecting && (
          <div className={styles.actions}>
            {latest && (
              <Link className="btn btn--primary" to={monthPath(latest)}>
                Открыть расходы
              </Link>
            )}
            {!dirty && <Button onClick={reset}>Выбрать другие файлы</Button>}
          </div>
        )}
      </Section>
      {active?.month &&
        children(active.month, {
          id: active.id,
          file: active.file,
          blocked: Boolean(inspecting || conflict(active, rows)),
          setPending,
          finish: (status, result) =>
            update(active.id, {
              status,
              exceptions: result?.open_exceptions.count,
              coverage: result && coverageLabel(result),
            }),
        })}
    </>
  );
}
