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
      {percent !== null && <progress aria-label="Разобрано по сумме" value={percent} max="100" />}
      <span>
        {preview ? "Останется" : "Осталось"} разобрать {formatMoney(remaining)} · {count}{" "}
        {pluralRu(count, ["операция", "операции", "операций"])}
      </span>
    </div>
  );
}

export function UndoCadenceDialog({
  data,
  receipt,
  previous,
  onClose,
}: {
  data: FullAnalysis;
  receipt: CadenceReceipt;
  previous: string | null;
  onClose: (status?: string) => void;
}) {
  const cache = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [finished, setFinished] = useState("");
  const [attempted, setAttempted] = useState(false);
  const confirmed = useRef(false);
  const conflictSeen = useRef(false);
  useLayoutEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  useEffect(() => {
    if (finished) onClose(finished);
  }, [finished, onClose]);
  const stale = data.editor.revision !== receipt.revision;
  async function submit() {
    if (pending) return;
    setPending(true);
    setError("");
    try {
      if (!attempted && !stale) {
        setAttempted(true);
        try {
          const result = await saveAnalysis(data, { kind: "undo_cadence", undo_id: receipt.id });
          confirmed.current = result.revision === receipt.before;
        } catch (cause) {
          conflictSeen.current = conflict(cause);
        }
      }
      // Always read, including after a lost PUT acknowledgement. Never repeat the write here.
      const fresh = await readAnalysis(data.month, previous);
      if (fresh.month !== data.month || fresh.comparison.previous !== data.comparison.previous)
        throw new Error();
      if (!dialog.current?.isConnected) return;
      const key = ["spending", "analysis", data.month, previous];
      await cache.cancelQueries({ queryKey: key, exact: true });
      await cache.invalidateQueries({ queryKey: ["spending", "analysis"], refetchType: "none" });
      cache.setQueryData(key, fresh);
      if (!stale && !conflictSeen.current && fresh.editor.revision === receipt.before) {
        setFinished(
          confirmed.current
            ? "Последняя разметка отменена"
            : "Прежние пометки подтверждены при проверке",
        );
      } else if (
        !conflictSeen.current &&
        !confirmed.current &&
        fresh.editor.revision === receipt.revision
      ) {
        setAttempted(false);
        setError("Разметка не изменилась. Можно повторить отмену.");
      } else setFinished("Разбор изменился. Проверь текущие пометки.");
    } catch {
      setError("Не удалось проверить результат отмены. Повтори чтение без повторной записи.");
    } finally {
      setPending(false);
    }
  }
  function cancel() {
    if (pending) return;
    if (attempted || stale) {
      void cache.invalidateQueries({ queryKey: ["spending", "analysis"] });
      onClose("Проверь текущие пометки.");
    } else onClose();
  }
  return (
    <dialog
      ref={dialog}
      className={form.paymentDialog}
      aria-label="Отмена последней разметки"
      onCancel={(e) => {
        e.preventDefault();
        cancel();
      }}
    >
      <div className={form.paymentForm}>
        <MonthNavigationGuard dirty={false} pending={pending} />
        <h2>Отменить последнюю разметку?</h2>
        <p>
          {formatMonthKey(data.month)} · {receipt.count}{" "}
          {pluralRu(receipt.count, ["покупка", "покупки", "покупок"])} на{" "}
          {formatMoney(receipt.amount)}. Вернётся прежняя регулярность этих покупок.
        </p>
        {stale && <p role="alert">Разбор изменился. Перечитай пометки.</p>}
        {error && <p role="alert">{error}</p>}
        <div className={form.dialogActions}>
          <Button disabled={pending} variant="ghost" onClick={cancel}>
            Закрыть
          </Button>
          <Button disabled={pending} onClick={() => void submit()}>
            {pending
              ? "Проверяем…"
              : stale || attempted
                ? "Проверить результат"
                : "Подтвердить отмену"}
          </Button>
        </div>
      </div>
    </dialog>
  );
}

function conflict(error: unknown) {
  return error instanceof ApiClientError && error.status === 409;
}

export type CadenceReceipt = {
  id: string;
  revision: string;
  before: string;
  count: number;
  amount: string;
};

export function DiaryCadenceDialog({
  initial,
  rows,
  initialSelection,
  currentRevision,
  previous,
  onClose,
}: {
  initial: FullAnalysis;
  rows: DiaryLine[];
  initialSelection?: string[];
  currentRevision: string;
  previous: string | null;
  onClose: (saved: boolean, receipt?: CadenceReceipt) => void;
}) {
  const cache = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const [search, setSearch] = useState("");
  const [onlySelected, setOnlySelected] = useState(false);
  const [selected, setSelected] = useState(() => new Set(initialSelection));
  const undo = useRef<CadenceReceipt | undefined>(undefined);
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
    if (finished !== null) onClose(finished, finished ? undo.current : undefined);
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
        if (ack.undo_id)
          undo.current = {
            id: ack.undo_id,
            revision,
            before: editor.revision,
            count: refs.length,
            amount: preview.data.amount,
          };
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
            <p>Выбери однотипные покупки. Изменится только их регулярность.</p>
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
