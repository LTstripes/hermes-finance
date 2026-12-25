import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiClientError, formatApiError } from "../../api/client";
import {
  type DiaryCoverage,
  type DiaryLine,
  type FullAnalysis,
  previewCadence,
  readAnalysis,
  type ReviewCadence,
  saveAnalysis,
} from "../../api/diaryAnalysis";
import { Button, Input, Select, Table, Td } from "../../components/ui";
import { formatMoney, formatMonthKey, formatPercent, pluralRu } from "../../lib/format";
import { MonthNavigationGuard } from "../MonthNavigationGuard";
import { analysisSources, shortDate } from "./common";
import styles from "./DiaryLife.module.css";
import form from "./Spending.module.css";

export function ReviewProgress({
  value,
  preview = false,
}: {
  value: DiaryCoverage;
  preview?: boolean;
}) {
  const { covered, total, remaining, remaining_count: count, percent } = value;
  if (total === null) return null;
  const rounded = formatPercent(percent, { share: true });
  const share =
    rounded === "100,0%" && remaining !== "0.00"
      ? ">99,9%"
      : rounded === "0,0%" && covered !== "0.00"
        ? "<0,1%"
        : rounded;
  return (
    <div className={styles.progress}>
      <strong>
        {percent !== null
          ? `${preview ? "После разметки" : "Разобрано"} ${share} · ${formatMoney(covered)} из ${formatMoney(total)}`
          : "При нулевой сумме доля не рассчитывается"}
      </strong>
      <span>
        {preview ? "Останется" : "Осталось"} разобрать {formatMoney(remaining)} · {count}{" "}
        {pluralRu(count, ["операция", "операции", "операций"])}
      </span>
    </div>
  );
}

function conflict(error: unknown) {
  return error instanceof ApiClientError && error.status === 409;
}

export function DiaryCadenceDialog({
  initial,
  rows,
  currentRevision,
  previous,
  onClose,
}: {
  initial: FullAnalysis;
  rows: DiaryLine[];
  currentRevision: string;
  previous: string | null;
  onClose: (saved: boolean) => void;
}) {
  const cache = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const [search, setSearch] = useState("");
  const [onlySelected, setOnlySelected] = useState(false);
  const [selected, setSelected] = useState(new Set<string>());
  const [cadence, setCadence] = useState<ReviewCadence | "">("");
  const [pending, setPending] = useState(false);
  const [accepted, setAccepted] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(false);
  const [error, setError] = useState("");
  const [finished, finish] = useState<boolean | null>(null);
  const { month, editor } = initial;
  const refs = [...selected];
  const preview = useQuery({
    queryKey: ["spending", "cadence-preview", month, editor.revision, refs],
    queryFn: ({ signal }) => previewCadence(initial, refs, signal),
    enabled: refs.length > 0 && !accepted && !refresh && editor.revision === currentRevision,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const stale = editor.revision !== currentRevision || conflict(preview.error);
  const reload = refresh || stale;
  const locked = pending || reload || Boolean(accepted);
  const needle = search.trim().toLocaleLowerCase("ru");
  const visible = rows.filter(
    (row) =>
      selected.has(row.ref) ||
      (!onlySelected &&
        [row.category, row.description].some((value) =>
          value.toLocaleLowerCase("ru").includes(needle),
        )),
  );
  useLayoutEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  // Let the navigation guard retire its Back entry before unmounting the dialog.
  useEffect(() => {
    if (finished !== null) onClose(finished);
  }, [finished, onClose]);

  function cancel() {
    if (pending) return;
    if (accepted || reload) void cache.invalidateQueries({ queryKey: ["spending", "analysis"] });
    finish(false);
  }
  function toggle(ref: string) {
    const next = new Set(selected);
    if (next.has(ref)) next.delete(ref);
    else next.add(ref);
    if (next.size === 0) setOnlySelected(false);
    setSelected(next);
    setError("");
  }
  async function submit() {
    if (pending) return;
    setPending(true);
    setError("");
    let revision = accepted;
    try {
      if (!reload && !revision) {
        if (!cadence || !preview.isSuccess || preview.isFetching || !refs.length) return;
        const ack = await saveAnalysis(initial, { kind: "cadence", refs, cadence });
        if (!ack.revision || ack.revision === editor.revision)
          throw new Error("Запись не подтверждена.");
        revision = ack.revision;
        setAccepted(revision);
      }
      const fresh = await readAnalysis(month, previous);
      if (fresh.month !== month || fresh.comparison.previous !== initial.comparison.previous) {
        throw new Error("Не удалось проверить выбранный месяц.");
      }
      const byRef = new Map(fresh.editor.rows.map((row) => [row.ref, row]));
      if (
        revision &&
        !reload &&
        (fresh.editor.revision !== revision ||
          !refs.every((ref) => byRef.get(ref)?.edit.cadence === cadence))
      ) {
        setRefresh(true);
        setError("Разбор изменился. Перечитай его и проверь пометки.");
        return;
      }
      if (!dialog.current?.isConnected) return;
      const key = ["spending", "analysis", month, previous];
      await cache.cancelQueries({ queryKey: key, exact: true });
      await cache.invalidateQueries({ queryKey: ["spending", "analysis"], refetchType: "none" });
      cache.setQueryData(key, fresh);
      finish(!reload);
    } catch (cause) {
      if (reload) setError("Не удалось перечитать разбор. Попробуй ещё раз.");
      else if (revision) {
        setError(
          "Пометки приняты, но не удалось проверить результат. Повтори чтение без повторной записи.",
        );
      } else if (conflict(cause)) {
        setRefresh(true);
        setError("Расходы или пометки изменились. Перечитай разбор и выбери покупки заново.");
      } else if (cause instanceof ApiClientError && cause.status > 0 && cause.status < 500) {
        setError(formatApiError(cause));
      } else {
        setRefresh(true);
        setError("Не удалось подтвердить запись. Перечитай разбор перед новым выбором.");
      }
    } finally {
      setPending(false);
    }
  }
  return (
    <dialog
      className={`${form.paymentDialog} ${styles.cadenceDialog}`}
      ref={dialog}
      aria-label="Регулярность покупок"
      onCancel={(e) => {
        e.preventDefault();
        cancel();
      }}
    >
      <div className={form.paymentForm}>
        <MonthNavigationGuard
          dirty={finished === null && (refs.length > 0 || Boolean(cadence)) && !accepted && !reload}
          pending={pending}
        />
        <header className={form.paymentHeader}>
          <div>
            <h2>Регулярность покупок · {formatMonthKey(month)}</h2>
            <p>Выбери однотипные покупки из очереди. Изменится только их регулярность.</p>
          </div>
        </header>
        <fieldset disabled={locked}>
          <div className={styles.filters}>
            <Input
              type="search"
              aria-label="Найти покупку"
              placeholder="Категория или описание"
              value={search}
              disabled={onlySelected}
              onChange={(e) => setSearch(e.target.value)}
            />
            <label className={form.paymentCheck}>
              <input
                type="checkbox"
                checked={onlySelected}
                disabled={!refs.length}
                onChange={(e) => setOnlySelected(e.target.checked)}
              />
              Только выбранные · {refs.length}
            </label>
          </div>
          {visible.length ? (
            <div className={styles.cadenceRows}>
              <Table className={styles.table}>
                <thead>
                  <tr>
                    <th aria-label="Выбор" />
                    <th>Дата и источник</th>
                    <th>Покупка</th>
                    <th className="num">Сумма</th>
                    <th className="num">Влияние</th>
                  </tr>
                </thead>
                <tbody>
                  {visible.map((row) => (
                    <tr key={row.ref} data-selected={selected.has(row.ref)}>
                      <Td>
                        <input
                          type="checkbox"
                          aria-label={`Выбрать операцию ${row.ref.slice(1)}`}
                          checked={selected.has(row.ref)}
                          onChange={() => toggle(row.ref)}
                        />
                      </Td>
                      <Td>
                        {shortDate(row.date)} · № {row.ref.slice(1)}
                        <small>{analysisSources[row.source]}</small>
                      </Td>
                      <Td>
                        {row.category}
                        {row.description !== row.category && <small>{row.description}</small>}
                        {row.payment && <small>Связь с отчётом · {row.payment.category}</small>}
                      </Td>
                      <Td numeric>{formatMoney(row.amount)}</Td>
                      <Td numeric>{formatMoney(row.impact)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </div>
          ) : (
            <p>Покупок по этому запросу нет.</p>
          )}
          <div className={styles.filters}>
            <Select
              aria-label="Регулярность для выбранных"
              value={cadence}
              onChange={(e) => setCadence(e.target.value as ReviewCadence | "")}
            >
              <option value="">Выбери регулярность</option>
              <option value="regular">Регулярный расход</option>
              <option value="subscription">Подписка</option>
              <option value="one_off">Разовая покупка</option>
            </Select>
            <div aria-live="polite">
              {!refs.length
                ? "Покупки не выбраны"
                : preview.isFetching
                  ? "Считаем остаток…"
                  : !reload &&
                    preview.isSuccess && (
                      <strong>
                        Выбрано {refs.length} на {formatMoney(preview.data.amount)} · влияние{" "}
                        {formatMoney(preview.data.impact)}
                      </strong>
                    )}
            </div>
          </div>
        </fieldset>
        {!reload && preview.isSuccess && !preview.isFetching && (
          <div aria-live="polite">
            <ReviewProgress value={preview.data.after} preview />
            {preview.data.refunds.length > 0 && (
              <details className={styles.disclosure}>
                <summary>Получат ту же пометку · возвраты {preview.data.refunds.length}</summary>
                {preview.data.refunds.map((r) => (
                  <div key={r.month + r.ref}>
                    {formatMonthKey(r.month)} · № {r.ref.slice(1)} · {formatMoney(r.amount)}
                  </div>
                ))}
              </details>
            )}
          </div>
        )}
        {(error || stale || preview.isError) && (
          <p className="inline-alert inline-alert--error" role="alert">
            {error ||
              (stale
                ? "Расходы или пометки изменились. Перечитай разбор и выбери покупки заново."
                : formatApiError(preview.error))}
          </p>
        )}
        <div className={form.dialogActions}>
          <Button variant="ghost" disabled={pending} onClick={cancel}>
            {reload || accepted ? "Закрыть" : "Отменить"}
          </Button>
          {preview.isError && !reload ? (
            <Button onClick={() => void preview.refetch()}>Пересчитать</Button>
          ) : (
            <Button
              variant="primary"
              onClick={() => void submit()}
              disabled={
                pending ||
                (!accepted && !reload && (!cadence || !preview.isSuccess || preview.isFetching))
              }
            >
              {pending
                ? "Проверяем…"
                : reload
                  ? "Перечитать разбор"
                  : accepted
                    ? "Проверить сохранение"
                    : "Подтвердить пометки"}
            </Button>
          )}
        </div>
      </div>
    </dialog>
  );
}
