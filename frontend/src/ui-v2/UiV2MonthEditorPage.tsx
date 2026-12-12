import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ComponentProps,
} from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router";

import { ApiClientError, formatApiError } from "../api/client";
import { createComment, deleteComment, listComments, moveComment } from "../api/comments";
import { getMonth, reopenMonth, updateMonth } from "../api/months";
import type { MonthlyComment, ReportingMonth } from "../api/types";
import {
  monthlyCloseReturnPath,
  parseMonthlyCloseReturnContext,
  withMonthlyCloseReturn,
} from "../components/month-close/navigation";
import { Button, ConfirmDialog } from "../components/ui";
import { formatDate, formatMonth } from "../lib/format";
import { SOURCE_LABELS, labelOf } from "../lib/labels";
import { queryKeys } from "../queryClient";
import { UiV2DataFrame, DataMonthContext } from "./UiV2DataShell";
import styles from "./UiV2MonthEditor.module.css";
import { MonthNavigationGuard } from "./MonthNavigationGuard";
import { MonthIncomeSection } from "./MonthIncomeSection";
import { UiV2MonthAssetsSection } from "./UiV2MonthAssetsSection";
import { UiV2MonthPositionsSection } from "./UiV2MonthPositionsSection";
import { UiV2MonthPayoutsSection } from "./UiV2MonthPayoutsSection";
import { UiV2MonthBudgetSection } from "./UiV2MonthBudgetSection";
import { UiV2MonthLiabilities } from "./UiV2MonthLiabilities";

const EDITOR_SECTIONS = {
  general: "Общие данные",
  income: "Зарплата и прочее",
  assets: "Активы",
  positions: "Позиции",
  payouts: "Выплаты",
  budget: "Бюджет",
  liabilities: "Долги и недвижимость",
  note: "Заметки",
} as const;
export type EditorSection = keyof typeof EDITOR_SECTIONS;

/** Leaf sections #559–#564 receive this exact-month contract, not a global save action. */
export type MonthEditorContext = {
  month: ReportingMonth;
  readOnly: boolean;
  refresh: () => Promise<ReportingMonth>;
  setDirty: (section: string, dirty: boolean) => void;
  onNavigationStateChange?: (state: { dirty: boolean; pending: boolean }) => void;
  returnToClose: string | null;
  workspace?: boolean;
  incompleteDraft?: boolean;
  setPending?: (section: string, value: boolean) => void;
};

function validMonthId(value: string | undefined): number | null {
  if (!value || !/^[1-9]\d*$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) ? id : null;
}

function selectedSection(params: URLSearchParams): EditorSection | null {
  const values = params.getAll("section");
  if (values.length === 0 || (values.length === 1 && values[0] === "general")) return "general";
  if (values.length === 1 && Object.hasOwn(EDITOR_SECTIONS, values[0]))
    return values[0] as EditorSection;
  return null;
}

export default function UiV2MonthEditorPage({
  embeddedMonthId,
  embeddedSection,
  incompleteDraft = false,
  onNavigationStateChange,
}: {
  embeddedMonthId?: number;
  embeddedSection?: EditorSection;
  incompleteDraft?: boolean;
  onNavigationStateChange?: (state: { dirty: boolean; pending: boolean }) => void;
} = {}) {
  const queryClient = useQueryClient();
  const { monthId: rawMonthId } = useParams();
  const embedded = embeddedMonthId !== undefined;
  const monthId = embeddedMonthId ?? validMonthId(rawMonthId);
  const [params] = useSearchParams();
  const location = useLocation();
  const section = embeddedSection ?? selectedSection(params);
  const monthQuery = useQuery({
    queryKey: ["month-editor", monthId],
    queryFn: ({ signal }) => getMonth(monthId as number, signal),
    enabled: monthId !== null,
    retry: false,
  });
  const identity = useRef<{ id: number; year: number; month: number } | null>(null);
  if (identity.current?.id !== monthId) identity.current = null;
  const fetchedMonth =
    monthQuery.isSuccess && monthQuery.data.id === monthId ? monthQuery.data : null;
  if (fetchedMonth && !identity.current) identity.current = { ...fetchedMonth };
  const month =
    fetchedMonth &&
    fetchedMonth.year === identity.current?.year &&
    fetchedMonth.month === identity.current?.month
      ? fetchedMonth
      : null;
  const [dirtySections, setDirtySections] = useState<Record<string, boolean>>({});
  const [pendingSections, setPendingSections] = useState<Record<string, boolean>>({});
  const setPending = useCallback(
    (name: string, value: boolean) =>
      setPendingSections((old) => (old[name] === value ? old : { ...old, [name]: value })),
    [],
  );
  const pending = Object.values(pendingSections).some(Boolean);
  const [confirmReread, setConfirmReread] = useState(false);
  const [rereadNotice, setRereadNotice] = useState<string | null>(null);
  const [rereadVersion, setRereadVersion] = useState(0);
  const [rereading, setRereading] = useState(false);
  const rereadOperation = useRef(0);
  const rereadScope = useRef(location.key);
  rereadScope.current = location.key;
  useEffect(() => {
    rereadScope.current = location.key;
    setRereading(false);
    setRereadNotice(null);
    return () => {
      rereadOperation.current += 1;
    };
  }, [location.key]);
  const setDirty = useCallback(
    (name: string, value: boolean) =>
      setDirtySections((previous) =>
        previous[name] === value ? previous : { ...previous, [name]: value },
      ),
    [],
  );
  const dirty = Object.values(dirtySections).some(Boolean);
  useEffect(() => {
    onNavigationStateChange?.({ dirty, pending });
  }, [dirty, pending, onNavigationStateChange]);
  useEffect(
    () => () => onNavigationStateChange?.({ dirty: false, pending: false }),
    [onNavigationStateChange],
  );

  const returnContext = parseMonthlyCloseReturnContext(params);
  const returnToClose = embedded
    ? `/v2/close?month=${monthId}`
    : returnContext && returnContext.monthId === monthId
      ? monthlyCloseReturnPath(returnContext)
      : null;
  const editorContext: MonthEditorContext | null = month
    ? {
        month,
        readOnly: month.status === "closed",
        refresh: async () => {
          const result = await monthQuery.refetch();
          if (
            !result.isSuccess ||
            result.data.id !== monthId ||
            result.data.year !== month.year ||
            result.data.month !== month.month
          )
            throw new Error("Месяц не подтверждён повторной загрузкой.");
          if (embedded) {
            queryClient.setQueryData<ReportingMonth[]>(queryKeys.months, (rows) =>
              rows?.map((row) => (row.id === result.data.id ? result.data : row)),
            );
            await queryClient.invalidateQueries({
              queryKey: queryKeys.monthCloseWorkflow(monthId),
            });
          }
          return result.data;
        },
        setDirty,
        onNavigationStateChange,
        returnToClose,
        workspace: embedded,
        incompleteDraft: embedded && month.status === "draft" && incompleteDraft,
        setPending,
      }
    : null;

  async function rereadSavedData() {
    if (!month || pending || rereading || monthQuery.isFetching) return;
    setConfirmReread(false);
    const token = ++rereadOperation.current;
    const scope = location.key;
    const active = () => token === rereadOperation.current && rereadScope.current === scope;
    setRereading(true);
    setRereadNotice("Перечитываем сохранённые данные…");
    try {
      const result = await monthQuery.refetch();
      if (!active()) return;
      const confirmed =
        result.isSuccess &&
        result.data.id === month.id &&
        result.data.year === month.year &&
        result.data.month === month.month;
      if (confirmed) {
        setDirtySections({});
        setRereadVersion((value) => value + 1);
        if (embedded) {
          queryClient.setQueryData<ReportingMonth[]>(queryKeys.months, (rows) =>
            rows?.map((row) => (row.id === result.data.id ? result.data : row)),
          );
          await queryClient.invalidateQueries({
            queryKey: queryKeys.monthCloseWorkflow(monthId as number),
          });
        }
      }
      setRereadNotice(
        confirmed
          ? "Сведения о месяце перечитаны. Сохранённые данные раздела загружаются заново."
          : "Не удалось перечитать сохранённые данные.",
      );
    } catch {
      if (active()) setRereadNotice("Не удалось перечитать сохранённые данные.");
    } finally {
      if (active()) setRereading(false);
    }
  }

  return (
    <MonthEditorFrame
      embedded={embedded}
      active="months"
      busy={monthQuery.isPending || monthQuery.isFetching}
      monthId={monthId ?? undefined}
      subtitle="Данные выбранного месяца сохраняются по разделам. Автоматического общего сохранения нет."
      title="Редактор месяца"
    >
      {!embedded && (
        <div className={styles.toolbar}>
          <Link
            to={
              monthId && returnContext?.monthId === monthId
                ? withMonthlyCloseReturn(
                    `/v2/data/months?month=${monthId}`,
                    monthId,
                    returnContext.step,
                    returnContext.origin,
                  )
                : monthId
                  ? `/v2/data/months?month=${monthId}`
                  : "/v2/data/months"
            }
          >
            ← Отчётные месяцы
          </Link>
          {returnToClose ? <Link to={returnToClose}>Вернуться к закрытию</Link> : null}
          {monthId && !returnToClose ? (
            <Link to={`/v2/close?month=${monthId}&step=final_review_close`}>
              Проверить и закрыть
            </Link>
          ) : null}
          <Button
            variant="ghost"
            disabled={!month || rereading || monthQuery.isFetching || dirty}
            onClick={() => void rereadSavedData()}
            type="button"
          >
            {monthQuery.isFetching ? "Перечитываем…" : "Перечитать сохранённые данные"}
          </Button>
        </div>
      )}
      {embedded ? (
        <Button
          variant="secondary"
          type="button"
          disabled={!month || pending || rereading || monthQuery.isFetching}
          onClick={() => setConfirmReread(true)}
        >
          Перечитать сохранённые данные
        </Button>
      ) : null}
      <ConfirmDialog
        open={confirmReread}
        title="Перечитать сохранённые данные?"
        description="Несохранённые изменения будут отброшены. Формы загрузятся заново."
        confirmLabel="Перечитать"
        cancelLabel="Отмена"
        busy={rereading}
        onCancel={() => setConfirmReread(false)}
        onConfirm={() => void rereadSavedData()}
      />
      {rereadNotice ? <p role="status">{rereadNotice}</p> : null}
      {!onNavigationStateChange && (
        <MonthNavigationGuard
          dirty={dirty}
          pending={pending}
          onDiscard={() => setDirtySections({})}
        />
      )}
      {monthId === null ? <p role="alert">Некорректный идентификатор месяца.</p> : null}
      {monthId !== null && monthQuery.isPending ? (
        <p role="status">Загружаем выбранный месяц…</p>
      ) : null}
      {monthQuery.isError ? (
        <div className={styles.warning} role="alert">
          <p>
            {monthQuery.error instanceof ApiClientError && monthQuery.error.status === 404
              ? "Запрошенный месяц не найден. Выбери месяц из списка явно."
              : `Не удалось загрузить месяц: ${formatApiError(monthQuery.error)}`}
          </p>
          <Button variant="secondary" onClick={() => void monthQuery.refetch()} type="button">
            Повторить загрузку
          </Button>
        </div>
      ) : null}
      {monthQuery.isSuccess && !month ? (
        <p role="alert">
          Период выбранного месяца изменился. Действия скрыты; выбери месяц из списка явно.
        </p>
      ) : null}
      {month && editorContext ? (
        <fieldset
          aria-busy={rereading}
          disabled={rereading}
          key={`${month.id}:${rereadVersion}`}
          style={{ border: 0, margin: 0, padding: 0, minWidth: 0 }}
        >
          {!embedded && <DataMonthContext month={month} automatic={false} />}
          {!embedded && (
            <p className={styles.status} role="status">
              {dirty ? "Есть несохранённые изменения" : "Изменения сохранены или не вносились"}
            </p>
          )}
          {!embedded && (
            <nav aria-label="Разделы редактора месяца" className={styles.tabs}>
              {Object.entries(EDITOR_SECTIONS).map(([id, label]) => {
                const next = new URLSearchParams(params);
                next.delete("section");
                if (id !== "general") next.set("section", id);
                const query = next.toString();
                return (
                  <Link
                    key={id}
                    aria-current={section === id ? "page" : undefined}
                    to={`${location.pathname}${query ? `?${query}` : ""}${location.hash}`}
                  >
                    {label}
                  </Link>
                );
              })}
            </nav>
          )}
          {section === null ? (
            <p className={styles.warning} role="alert">
              Неизвестный раздел. Выбери раздел редактора.
            </p>
          ) : (
            <>
              {section === "general" ? (
                <GeneralSection
                  key={month.id}
                  context={editorContext}
                  requestReopen={
                    params.getAll("action").length === 1 && params.get("action") === "reopen"
                  }
                />
              ) : null}
              {section === "income" ? (
                <MonthIncomeSection key={month.id} context={editorContext} />
              ) : null}
              {section === "assets" ? (
                <UiV2MonthAssetsSection key={month.id} context={editorContext} />
              ) : null}
              {section === "positions" ? (
                <UiV2MonthPositionsSection key={month.id} context={editorContext} />
              ) : null}
              {section === "payouts" ? (
                <UiV2MonthPayoutsSection key={month.id} context={editorContext} />
              ) : null}
              {section === "budget" ? (
                <UiV2MonthBudgetSection key={month.id} context={editorContext} />
              ) : null}
              {section === "liabilities" ? (
                <UiV2MonthLiabilities key={month.id} context={editorContext} />
              ) : null}
              {section === "note" ? <NoteSection key={month.id} context={editorContext} /> : null}
            </>
          )}
        </fieldset>
      ) : null}
    </MonthEditorFrame>
  );
}

function MonthEditorFrame({
  embedded,
  children,
  ...props
}: ComponentProps<typeof UiV2DataFrame> & { embedded: boolean }) {
  return embedded ? (
    <div className={styles.embedded} data-month-editor>
      {children}
    </div>
  ) : (
    <UiV2DataFrame {...props}>
      <div data-month-editor>{children}</div>
    </UiV2DataFrame>
  );
}

function GeneralSection({
  context,
  requestReopen = false,
}: {
  context: MonthEditorContext;
  requestReopen?: boolean;
}) {
  const { month, readOnly, refresh, setDirty } = context;
  const queryClient = useQueryClient();
  const [snapshotDate, setSnapshotDate] = useState(month.snapshot_date);
  const [baseline, setBaseline] = useState(month.snapshot_date);
  const [saving, setSaving] = useState(false);
  const [reopening, setReopening] = useState(false);
  const [confirmReopen, setConfirmReopen] = useState(requestReopen && readOnly);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const operation = useRef(0);
  const dirty = snapshotDate !== baseline;
  useEffect(() => {
    context.setPending?.("general", saving || reopening);
    return () => context.setPending?.("general", false);
  }, [context.setPending, saving, reopening]);

  useEffect(() => setDirty("general", dirty), [dirty, setDirty]);
  useEffect(
    () => () => {
      operation.current += 1;
      setDirty("general", false);
    },
    [setDirty],
  );
  useEffect(() => {
    if (dirty) return;
    setSnapshotDate(month.snapshot_date);
    setBaseline(month.snapshot_date);
  }, [month.snapshot_date, dirty]);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (readOnly || !dirty || saving || reopening) return;
    const token = ++operation.current;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const changed = await updateMonth(month.id, { snapshot_date: snapshotDate });
      if (changed.id !== month.id || changed.status !== "draft")
        throw new Error("Ответ сохранения не подтверждает выбранный черновик.");
      const fresh = await refresh();
      if (fresh.status !== "draft" || fresh.snapshot_date !== snapshotDate)
        throw new Error("Сохранение не подтверждено повторной загрузкой месяца.");
      if (operation.current === token) {
        setBaseline(fresh.snapshot_date);
        setDirty("general", false);
        context.onNavigationStateChange?.({ dirty: false, pending: false });
        setNotice("Общие данные сохранены и подтверждены.");
      }
    } catch (cause) {
      if (operation.current === token) setError(formatApiError(cause));
    } finally {
      if (operation.current === token) setSaving(false);
    }
  }

  async function confirm() {
    if (!readOnly || reopening) return;
    const token = ++operation.current;
    setReopening(true);
    setError(null);
    setNotice(null);
    try {
      const before = await refresh();
      if (operation.current !== token) return;
      if (before.status !== "closed") throw new Error("Месяц уже открыт. Состояние перечитано.");
      const result = await reopenMonth(month.id);
      if (
        result.id !== month.id ||
        result.year !== month.year ||
        result.month !== month.month ||
        result.status !== "draft"
      )
        throw new Error("Reopen не подтверждён ответом API.");
      const fresh = await refresh();
      if (fresh.status !== "draft") throw new Error("Reopen не подтверждён повторной загрузкой.");
      if (operation.current === token) {
        setConfirmReopen(false);
        setSnapshotDate(fresh.snapshot_date);
        setBaseline(fresh.snapshot_date);
        setNotice("Месяц открыт для редактирования. Данные перечитаны.");
      }
    } catch (cause) {
      if (operation.current === token) setError(formatApiError(cause));
    } finally {
      await queryClient.invalidateQueries({ refetchType: "none" });
      if (operation.current === token) setReopening(false);
    }
  }

  return (
    <section aria-label="Общие данные месяца" className={styles.panel}>
      {!context.workspace && <h2>Общие данные</h2>}
      {readOnly ? (
        <div className={styles.snapshotCard}>
          {!context.workspace ? (
            <>
              <strong>{formatDate(month.snapshot_date)}</strong>
              <p>{formatMonth(month.year, month.month)}</p>
            </>
          ) : null}
          <small>Источник: {labelOf(SOURCE_LABELS, month.source)}</small>
        </div>
      ) : null}
      {!readOnly ? (
        <form className={styles.form} onSubmit={(event) => void save(event)}>
          <label>
            Дата снимка
            <input
              disabled={readOnly || saving}
              onChange={(event) => {
                setSnapshotDate(event.target.value);
                setNotice(null);
              }}
              required
              type="date"
              value={snapshotDate}
            />
          </label>
          <p>Источник: {labelOf(SOURCE_LABELS, month.source)}</p>
          <p>
            Снимок: {formatDate(month.snapshot_date)} · {formatMonth(month.year, month.month)}
          </p>
          {!readOnly ? (
            <Button variant="primary" disabled={!dirty || saving} type="submit">
              {saving ? "Сохраняем…" : "Сохранить общие данные"}
            </Button>
          ) : null}
        </form>
      ) : null}
      {readOnly && !context.workspace ? (
        <Button
          variant="secondary"
          disabled={reopening}
          onClick={() => setConfirmReopen(true)}
          type="button"
        >
          Открыть для редактирования
        </Button>
      ) : null}
      {error ? (
        <p className={styles.warning} role="alert">
          {error}
        </p>
      ) : null}
      {notice ? (
        <p role="status">
          {context.workspace && notice === "Общие данные сохранены и подтверждены."
            ? "Сохранено"
            : notice}
        </p>
      ) : null}
      <ConfirmDialog
        busy={reopening}
        cancelLabel="Отмена"
        confirmLabel="Открыть месяц"
        description="Закрытый месяц станет черновиком. Сохранённые подтверждения и результаты требуют повторной проверки перед новым закрытием."
        onCancel={() => setConfirmReopen(false)}
        onConfirm={() => void confirm()}
        open={confirmReopen}
        title="Открыть месяц для редактирования?"
      />
    </section>
  );
}

function NoteSection({ context }: { context: MonthEditorContext }) {
  const { month, readOnly, setDirty } = context;
  const queryClient = useQueryClient();
  const commentsQuery = useQuery({
    queryKey: ["month-notes", month.id],
    queryFn: ({ signal }) => listComments(month.id, signal),
    retry: false,
  });
  const comments = commentsQuery.data ?? [];
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<MonthlyComment | null>(null);
  useEffect(() => {
    context.setPending?.("note", busy);
    return () => context.setPending?.("note", false);
  }, [context.setPending, busy]);
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
      setDirty("note", false);
    };
  }, [setDirty]);
  useEffect(() => setDirty("note", text.trim().length > 0), [text, setDirty]);

  async function readBack() {
    const result = await commentsQuery.refetch();
    if (!result.isSuccess) throw new Error("Заметки не подтверждены повторной загрузкой.");
    return result.data;
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    const value = text.trim();
    if (readOnly || busy || !value) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const created = await createComment({ reporting_month_id: month.id, text: value });
      if (created.reporting_month_id !== month.id)
        throw new Error("Ответ не подтверждает выбранный месяц.");
      const fresh = await readBack();
      if (!fresh.some((row) => row.id === created.id && row.reporting_month_id === month.id))
        throw new Error("Заметка не подтверждена повторной загрузкой.");
      if (active.current) {
        setText("");
        setNotice("Заметка сохранена и подтверждена.");
      }
    } catch (cause) {
      if (active.current) setError(formatApiError(cause));
    } finally {
      if (active.current) setBusy(false);
    }
  }

  async function mutate(
    action: () => Promise<unknown>,
    expected: (rows: MonthlyComment[]) => boolean,
  ) {
    if (readOnly || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
      const fresh = await readBack();
      if (!expected(fresh))
        throw new Error("Изменение заметок не подтверждено повторной загрузкой.");
      await queryClient.invalidateQueries({
        queryKey: ["month-notes", month.id],
        refetchType: "none",
      });
      if (active.current) {
        setDeleteTarget(null);
        setNotice("Заметки обновлены.");
      }
    } catch (cause) {
      if (active.current) setError(formatApiError(cause));
    } finally {
      if (active.current) setBusy(false);
    }
  }

  return (
    <section aria-label="Заметки месяца" className={styles.panel}>
      {!context.workspace && <h2>Заметки месяца</h2>}
      {commentsQuery.isPending ? <p role="status">Загружаем заметки…</p> : null}
      {commentsQuery.isError ? (
        <p className={styles.warning} role="alert">
          Не удалось загрузить заметки: {formatApiError(commentsQuery.error)}
        </p>
      ) : null}
      {commentsQuery.isSuccess && comments.length === 0 ? <p>Заметок пока нет.</p> : null}
      {commentsQuery.isSuccess && comments.length > 0 ? (
        readOnly ? (
          <div className={styles.notes}>
            {comments.map((comment) => (
              <p key={comment.id} className={styles.noteText}>
                {comment.text}
              </p>
            ))}
          </div>
        ) : (
          <ol className={styles.notes}>
            {comments.map((comment, index) => (
              <li key={comment.id}>
                <p className={styles.noteText}>{comment.text}</p>
                {!readOnly ? (
                  <span className={styles.noteActions}>
                    <Button
                      variant="ghost"
                      aria-label={`Переместить заметку ${index + 1} выше`}
                      disabled={busy || index === 0}
                      onClick={() =>
                        void mutate(
                          () => moveComment(comment.id, comment.position - 1),
                          (rows) =>
                            rows.some(
                              (row) =>
                                row.id === comment.id && row.position === comment.position - 1,
                            ),
                        )
                      }
                      type="button"
                    >
                      ↑
                    </Button>
                    <Button
                      variant="ghost"
                      aria-label={`Переместить заметку ${index + 1} ниже`}
                      disabled={busy || index === comments.length - 1}
                      onClick={() =>
                        void mutate(
                          () => moveComment(comment.id, comment.position + 1),
                          (rows) =>
                            rows.some(
                              (row) =>
                                row.id === comment.id && row.position === comment.position + 1,
                            ),
                        )
                      }
                      type="button"
                    >
                      ↓
                    </Button>
                    <Button
                      variant="ghost"
                      disabled={busy}
                      onClick={() => setDeleteTarget(comment)}
                      type="button"
                    >
                      Удалить
                    </Button>
                  </span>
                ) : null}
              </li>
            ))}
          </ol>
        )
      ) : null}
      {!readOnly && commentsQuery.isSuccess ? (
        <form className={styles.form} onSubmit={(event) => void add(event)}>
          <label>
            Новая заметка{" "}
            <input
              onChange={(event) => {
                setText(event.target.value);
                setNotice(null);
              }}
              required
              value={text}
            />
          </label>
          <Button variant="primary" disabled={busy || !text.trim()} type="submit">
            {busy ? "Сохраняем…" : "Добавить заметку"}
          </Button>
        </form>
      ) : null}
      {error ? (
        <p className={styles.warning} role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p role="status">{notice}</p> : null}
      <ConfirmDialog
        busy={busy}
        cancelLabel="Отмена"
        confirmLabel="Удалить"
        danger
        description={deleteTarget ? `Удалить заметку #${deleteTarget.position}?` : ""}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (deleteTarget)
            void mutate(
              () => deleteComment(deleteTarget.id),
              (rows) => !rows.some((row) => row.id === deleteTarget.id),
            );
        }}
        open={deleteTarget !== null}
        title="Удалить заметку?"
      />
    </section>
  );
}
