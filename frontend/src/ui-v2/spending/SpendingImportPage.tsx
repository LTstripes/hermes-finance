import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { ApiClientError } from "../../api/client";
import {
  type EntryLink,
  type FileKind,
  type PreviewDecision,
  type Resolution,
  type SpendingException,
  type SpendingMonth,
  type SpendingPreview,
  spendingApi,
} from "../../api/spending";
import { Button, ConfirmDialog } from "../../components/ui";
import { formatMonthKey, pluralRu } from "../../lib/format";
import { useIntake, useSelectedStatement } from "../IntakeFiles";
import { MonthNavigationGuard } from "../MonthNavigationGuard";
import sheet from "../ReportSheet.module.css";
import { UiV2Shell } from "../UiV2Shell";
import { UiV2Notice, UiV2Skeleton, UiV2WidgetState } from "../UiV2StateBlocks";
import { spendingMonthForm } from "../uiV2Copy";
import {
  currentMonth,
  importPath,
  invalidateDiaryComparison,
  MonthSelect,
  monthPath,
  Section,
  shiftMonth,
  TemplateButton,
  validMonth,
} from "./common";
import { useDiaryReturn } from "./ExpenseTabs";
import { PendingPayments } from "./PendingPayments";
import { previewHeading } from "./previewCopy";
import styles from "./Spending.module.css";
import { type ResolvedException, SpendingExceptions } from "./SpendingExceptions";
import { type HistoryStep, SpendingHistoryImport } from "./SpendingHistoryImport";
import {
  FormatErrors,
  PreviewDetails,
  TotalChange,
  UnreadableRows,
} from "./SpendingPreviewDetails";

type Files = Partial<Record<FileKind, File>>;
type Request = "preview" | "decide" | "apply" | "verify";
type Failure = "preview" | "decide" | "stale" | "readback";
const excelWarning =
  "Это файл Excel. В Альфа-Банке выгрузите выписку в формате CSV и выбери её здесь.";
const backTitle = "Выйти без применения?";
const backCopy = "Решения на этой странице не сохранятся. Загруженные ранее траты не изменятся.";

function decisionBody(item: SpendingException, decision: Resolution): PreviewDecision | null {
  if (item.expense_entry_id && (decision.action === "link" || decision.action === "separate"))
    return {
      entry_links: [
        {
          expense_entry_id: item.expense_entry_id,
          action: decision.action,
          operation_ids: decision.operation_ids,
          remember: decision.remember,
        },
      ],
    };
  if (
    !item.fingerprint ||
    item.ordinal === undefined ||
    ["link", "unlink", "acknowledge"].includes(decision.action)
  )
    return null;
  const { id: _id, action, operation_ids: _operations, ...fields } = decision;
  if (action === "link" || action === "unlink" || action === "acknowledge") return null;
  return { choices: [{ ...fields, action, fingerprint: item.fingerprint, ordinal: item.ordinal }] };
}

function readbackMatches(applied: SpendingMonth, saved: SpendingMonth) {
  // Both responses use the diary read model. Check its full saved projection,
  // including source coverage, operation identities and open exceptions.
  return saved.loaded && JSON.stringify(applied) === JSON.stringify(saved);
}

function UploadFiles({
  month,
  files,
  changeFiles,
  changeMonth,
  busy,
  onCheck,
}: {
  month: string;
  files: Files;
  changeFiles: (kind: FileKind, file?: File) => void;
  changeMonth: (month: string) => void;
  busy: Request | null;
  onCheck: () => void;
}) {
  const [invalidFiles, setInvalidFiles] = useState<Partial<Record<FileKind, string>>>({});
  const today = new Date();
  const now = currentMonth(today);
  return (
    <fieldset className={styles.fileForm} disabled={busy !== null}>
      <div className={styles.formGrid}>
        <MonthSelect month={month} onChange={changeMonth} />
        {(month === now || (month === shiftMonth(now, -1) && today.getDate() <= 5)) && (
          <p className={sheet.muted}>
            Банк ещё проводит покупки за этот месяц. Платежи в обработке можно проверить отдельно.
          </p>
        )}
        {(
          [
            ["statement", ".csv,.pdf", "Выписка Альфа-Банка (CSV) или Сбера (PDF)"],
            ["manual", ".md", "Ручной файл (.md)"],
          ] as const
        ).map(([kind, accept, title]) => (
          <div className={styles.fileField} key={kind}>
            <strong>{title}</strong>
            {kind === "statement" && (
              <p className={sheet.muted}>
                Загружай выписки по одной. Примени первую, затем выбери следующую. Для Сбера нужен
                исходный PDF по рублёвому платёжному счёту. Из выписки за несколько месяцев попадут
                только операции выбранного месяца. Для следующего выбери тот же PDF.
              </p>
            )}
            <div className={styles.actions}>
              <label className="btn btn--secondary">
                Выбрать файл
                <input
                  aria-label={title}
                  accept={accept}
                  type="file"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    event.target.value = "";
                    if (!file) return;
                    if (/\.xlsx?$/i.test(file.name)) {
                      setInvalidFiles({ ...invalidFiles, [kind]: excelWarning });
                      changeFiles(kind, undefined);
                    } else {
                      setInvalidFiles({ ...invalidFiles, [kind]: undefined });
                      changeFiles(kind, file);
                    }
                  }}
                />
              </label>
              <span className={sheet.muted}>{files[kind]?.name ?? "не выбран"}</span>
              {files[kind] && (
                <Button
                  variant="ghost"
                  aria-label={`Очистить: ${title}`}
                  onClick={() => changeFiles(kind, undefined)}
                >
                  ✕
                </Button>
              )}
              {invalidFiles[kind] && (
                <span role="alert" className={styles.negative}>
                  {invalidFiles[kind]}
                </span>
              )}
            </div>
          </div>
        ))}
        <div className={styles.actions}>
          <TemplateButton month={month} />
        </div>
        <div className={styles.actions}>
          <Button
            variant="primary"
            disabled={busy !== null || (!files.statement && !files.manual)}
            onClick={onCheck}
          >
            {busy === "preview" ? "Проверяем…" : "Проверить"}
          </Button>
        </div>
      </div>
    </fieldset>
  );
}

function SavedReview({ month }: { month: string }) {
  const navigate = useNavigate();
  const cache = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [resolved, setResolved] = useState<ResolvedException[]>([]);
  const exceptions = useQuery({
    queryKey: ["spending", "exceptions", month],
    queryFn: ({ signal }) => spendingApi.exceptions(month, signal),
  });
  const categories = useQuery({
    queryKey: ["spending", "categories"],
    queryFn: ({ signal }) => spendingApi.categories(signal),
  });
  async function resolve(item: SpendingException, decision: Resolution) {
    await save(
      async () => (await spendingApi.resolve(month, decision)).exceptions,
      () => setResolved((previous) => [...previous, { item, decision }]),
    );
  }
  async function save(
    send: () => ReturnType<typeof spendingApi.exceptions>,
    onSuccess?: () => void,
  ) {
    if (busy) return;
    setBusy(true);
    setFailed(false);
    try {
      const result = await send();
      const confirmed = await spendingApi.exceptions(month);
      if (JSON.stringify(result) !== JSON.stringify(confirmed)) throw new Error();
      cache.setQueryData(["spending", "exceptions", month], confirmed);
      await cache.invalidateQueries({ queryKey: ["spending"] });
      onSuccess?.();
    } catch {
      setFailed(true);
      await exceptions.refetch();
      await cache.invalidateQueries({ queryKey: ["spending"], refetchType: "none" });
    } finally {
      invalidateDiaryComparison(cache);
      setBusy(false);
    }
  }
  return (
    <>
      <div className={styles.actions}>
        <span>{formatMonthKey(month)}</span>
        <Button disabled={busy} onClick={() => navigate(importPath(month))}>
          Загрузить заново
        </Button>
      </div>
      {failed && (
        <UiV2Notice title="Не удалось подтвердить сохранение" alert>
          Проверь траты {spendingMonthForm(month, "genitive")}.
        </UiV2Notice>
      )}
      {exceptions.isError || categories.isError ? (
        <UiV2WidgetState
          retry={() => void Promise.all([exceptions.refetch(), categories.refetch()])}
        />
      ) : !exceptions.data || !categories.data ? (
        <UiV2Skeleton label="Загружаем исключения" />
      ) : (
        <Section title="Нужно решить">
          {exceptions.data.pending_items?.length && exceptions.data.pending_token ? (
            <PendingPayments
              key={exceptions.data.pending_token}
              items={exceptions.data.pending_items}
              disabled={busy || exceptions.isFetching}
              saved
              onChoose={(pending) => {
                const token = exceptions.data?.pending_token;
                if (token) void save(() => spendingApi.savePending(month, token, pending));
              }}
            />
          ) : null}
          <SpendingExceptions
            month={month}
            items={exceptions.data.items}
            resolved={resolved}
            categories={categories.data}
            disabled={busy}
            saved
            onResolve={(item, decision) => void resolve(item, decision)}
          />
          {exceptions.data.items.length === 0 && !exceptions.data.pending_items?.length && (
            <UiV2WidgetState title="Открытых исключений нет" />
          )}
        </Section>
      )}
    </>
  );
}

type DraftChoice = ResolvedException | { separate: EntryLink };
type UploadProps = { month: string } & (
  | { history: HistoryStep }
  | { changeMonth: (next: string) => void; startHistory: (files: File[]) => void }
);

function Upload(props: UploadProps) {
  const back = useDiaryReturn(props.month);
  const { month } = props;
  const history = "history" in props ? props.history : null;
  const navigate = useNavigate();
  const cache = useQueryClient();
  const selected = useSelectedStatement(month);
  const [files, setFiles] = useState<Files>(() =>
    history ? { statement: history.file } : selected,
  );
  const [confirmSkip, setConfirmSkip] = useState(false);
  const [choices, setChoices] = useState<DraftChoice[]>([]);
  const [lostChoices, setLostChoices] = useState(false);
  const [preview, setPreview] = useState<SpendingPreview | null>(null);
  const resolved = choices.filter((choice) => "item" in choice);
  const [confirmed, setConfirmed] = useState(false);
  const [partial, setPartial] = useState(false);
  const [skipped, setSkipped] = useState(false);
  const [busy, setBusy] = useState<Request | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [receiptNote, setReceiptNote] = useState("");
  const request = useRef<Request | null>(null);
  const categories = useQuery({
    queryKey: ["spending", "categories"],
    queryFn: ({ signal }) => spendingApi.categories(signal),
    enabled: Boolean(preview),
  });

  function changeFiles(kind: FileKind, file?: File) {
    setFiles((current) => ({ ...current, [kind]: file }));
    setPreview(null);
    setChoices([]);
    setLostChoices(false);
    setFailure(null);
    setConfirmed(false);
    setPartial(false);
    setSkipped(false);
  }
  function begin(next: Request) {
    if (request.current) return false;
    request.current = next;
    if (next === "apply" || next === "verify") history?.setPending(true);
    setBusy(next);
    setReceiptNote("");
    setFailure(null);
    return true;
  }
  function end() {
    if (request.current === "apply" || request.current === "verify") history?.setPending(false);
    request.current = null;
    setBusy(null);
  }
  async function check(replay = false) {
    if (!begin("preview")) return;
    setConfirmed(false);
    setPartial(false);
    try {
      let next = await spendingApi.preview(month, files);
      if (next.month !== month) throw new Error();
      const carried: DraftChoice[] = [];
      if (replay) {
        if (skipped) {
          const lines = next.file_errors.flatMap((error) =>
            error.file === "manual" && error.line !== undefined ? [error.line] : [],
          );
          if (lines.length)
            next = await spendingApi.decide(next.preview_id, { skip_error_lines: lines });
        }
        // Replay in confirmation order: separating a prior automatic match
        // can free a purchase for a subsequent explicit link.
        for (const old of choices) {
          if ("separate" in old) {
            if (
              !next.entry_links.some(
                (link) => JSON.stringify(link) === JSON.stringify(old.separate),
              )
            )
              continue;
            next = await spendingApi.decide(next.preview_id, {
              entry_links: [
                { expense_entry_id: old.separate.expense_entry_id, action: "separate" },
              ],
            });
            carried.push(old);
            continue;
          }
          const item = next.exceptions.find(
            (entry) =>
              entry.id === old.item.id ||
              (old.item.fingerprint &&
                entry.fingerprint === old.item.fingerprint &&
                entry.ordinal === old.item.ordinal),
          );
          if (!item || item.saved_only || item.group !== old.item.group) continue;
          if (old.decision.action === "link" && old.decision.remember && !item.recurring) continue;
          const body = decisionBody(item, old.decision);
          if (!body) continue;
          if (
            old.decision.duplicate_of_id != null &&
            !item.candidates.some((candidate) => candidate.id === old.decision.duplicate_of_id)
          )
            continue;
          if (
            old.decision.operation_ids?.some(
              (id) =>
                !item.candidates.some((candidate) => candidate.id === id) ||
                next.entry_links.some(
                  (link) =>
                    link.confirmed &&
                    link.expense_entry_id !== item.expense_entry_id &&
                    link.operation_ids.includes(id),
                ),
            )
          )
            continue;
          next = await spendingApi.decide(next.preview_id, body);
          carried.push({ item, decision: old.decision });
        }
      } else {
        setSkipped(false);
      }
      setLostChoices(
        replay && (carried.length !== choices.length || Boolean(preview?.pending_items?.length)),
      );
      setChoices(carried);
      setPreview(next);
    } catch {
      setFailure("preview");
    } finally {
      end();
    }
  }
  // Each history month gets a fresh Upload instance, never a prefetched preview.
  const started = useRef(false);
  const heading = useRef<HTMLParagraphElement>(null);
  const checkOnEntry = useEffectEvent(() => void check());
  useEffect(() => {
    if (!history || started.current) return;
    started.current = true;
    heading.current?.focus();
    checkOnEntry();
  }, [history]);

  async function decide(body: PreviewDecision, entry?: DraftChoice) {
    if (!preview || !begin("decide")) return false;
    try {
      setPreview(
        await spendingApi.decide(preview.preview_id, { ...body, revision: preview.revision }),
      );
      setConfirmed(false);
      setPartial(false);
      if (entry)
        setChoices((previous) => [
          ...previous.filter(
            (old) => !("item" in old && "item" in entry && old.item.id === entry.item.id),
          ),
          entry,
        ]);
      return true;
    } catch (error) {
      setFailure(
        error instanceof ApiClientError && [404, 409].includes(error.status) ? "stale" : "decide",
      );
      return false;
    } finally {
      end();
    }
  }
  function finishApply(
    saved: SpendingMonth,
    counts: { added: number; changed: number; removed: number },
  ) {
    cache.setQueryData(["spending", "month", month], saved);
    void cache.invalidateQueries({ queryKey: ["spending"], refetchType: "none" });
    if (history) {
      history.finish("saved", saved);
      return;
    }
    setLeaving(true);
    navigate(back.to, { replace: true, state: { ...back.state, spending: { month, ...counts } } });
  }
  async function verifySave() {
    if (!preview || !begin("verify")) return;
    try {
      const { month: saved, ...counts } = await spendingApi.appliedResult(preview.preview_id);
      if (!saved.loaded || saved.month !== month) throw new Error();
      finishApply(saved, counts);
    } catch (error) {
      if (error instanceof ApiClientError && error.status === 409) {
        setReceiptNote(error.message);
      } else if (error instanceof ApiClientError && error.status === 404) {
        setReceiptNote("Квитанция загрузки пока недоступна или срок проверки истёк.");
      }
      setFailure("readback");
    } finally {
      end();
    }
  }
  async function apply() {
    if (!preview || blocked || !begin("apply")) return;
    let result: Awaited<ReturnType<typeof spendingApi.apply>>;
    try {
      result = await spendingApi.apply(
        preview.preview_id,
        confirmed,
        skipped,
        partial,
        preview.revision,
      );
    } catch (error) {
      setFailure(
        error instanceof ApiClientError && [404, 409].includes(error.status) ? "stale" : "readback",
      );
      end();
      return;
    } finally {
      // A lost response may still mean that the server committed the import.
      invalidateDiaryComparison(cache);
    }
    try {
      const { month: applied, ...counts } = result;
      const saved = await spendingApi.month(month);
      if (saved.month !== month || !readbackMatches(applied, saved)) throw new Error();
      finishApply(saved, counts);
    } catch {
      setFailure("readback");
    } finally {
      end();
    }
  }
  const manualRows =
    preview?.file_errors.filter((error) => error.file === "manual" && error.line !== undefined) ??
    [];
  const missingManual = Boolean(
    files.manual && preview && !preview.sets.some((set) => set.kind === "manual"),
  );
  const missingStatement = Boolean(
    files.statement && preview && !preview.sets.some((set) => set.kind === "statement"),
  );
  const stale = preview?.stale || failure === "stale";
  // A lost decision response can leave the server draft ahead of the screen.
  const needsRecheck = stale || failure === "decide" || failure === "preview";
  const blocked =
    busy !== null ||
    history?.blocked ||
    needsRecheck ||
    failure === "readback" ||
    !preview?.applicable ||
    (preview.blocking.needs_partial_confirmation && !partial) ||
    (preview.blocking.needs_removal_confirmation && !confirmed);
  const hasPreview = Boolean(preview);
  const exceptions =
    preview?.exceptions.map((item) => {
      if (item.group !== "new_category") return item;
      const row = preview.operations?.find(
        (operation) =>
          operation.fingerprint === item.fingerprint && operation.ordinal === item.ordinal,
      );
      return row?.category ? { ...item, category: row.category } : item;
    }) ?? [];
  const deferred = exceptions.length;
  function skip() {
    if (!request.current) history?.finish(failure === "readback" ? "uncertain" : "skipped");
  }
  const skipButton = history && (
    <Button
      disabled={busy !== null}
      onClick={(event) => {
        if (event.detail > 1) return;
        if (
          choices.length ||
          confirmed ||
          partial ||
          preview?.pending_items?.some((r) => r.pending_decision) ||
          failure === "readback"
        )
          setConfirmSkip(true);
        else skip();
      }}
    >
      {failure === "readback" ? "Продолжить без подтверждения" : "Пропустить месяц"}
    </Button>
  );
  return (
    <>
      {!history && !leaving && (
        <MonthNavigationGuard
          dirty={hasPreview && failure !== "readback"}
          pending={busy === "apply" || busy === "verify"}
          discardTitle={backTitle}
          discardDescription={backCopy}
          discardLabel="Выйти"
        />
      )}
      {"changeMonth" in props ? (
        <>
          <UploadFiles
            {...{ month, files, busy }}
            changeFiles={changeFiles}
            changeMonth={props.changeMonth}
            onCheck={() => void check()}
          />
          {!files.statement && !files.manual && (
            <div className={styles.fileField}>
              <label className="btn btn--secondary">
                Выбрать несколько выписок
                <input
                  aria-label="Выбрать несколько выписок"
                  type="file"
                  accept=".csv"
                  multiple
                  onChange={(event) => {
                    const selected = Array.from(event.target.files ?? []);
                    event.target.value = "";
                    if (selected.length) props.startHistory(selected);
                  }}
                />
              </label>
              <span className={sheet.muted}>
                Для истории выбери по одному CSV Альфа-Банка за месяц. Каждый месяц применишь
                отдельно.
              </span>
            </div>
          )}
        </>
      ) : (
        <>
          <p ref={heading} tabIndex={-1} className={styles.activeFile}>
            <strong>{formatMonthKey(month)}</strong> · {props.history.file.name}
            {busy === "preview" && " · Проверяем…"}
          </p>
          {(!preview?.sets.length || failure === "readback" || busy === "verify") && skipButton}
          <ConfirmDialog
            open={confirmSkip}
            title={failure === "readback" ? "Продолжить без подтверждения?" : "Пропустить месяц?"}
            description={
              failure === "readback"
                ? "Выписка могла сохраниться. Проверь расходы этого месяца отдельно."
                : "Решения по этой выписке не сохранятся."
            }
            cancelLabel="Остаться"
            confirmLabel={failure === "readback" ? "Продолжить" : "Пропустить"}
            onCancel={() => setConfirmSkip(false)}
            onConfirm={skip}
          />
        </>
      )}
      {failure === "preview" && (
        <UiV2Notice title="Проверка не выполнена" retry={() => void check(hasPreview)}>
          Файлы не загружены, данные не изменились. Попробуй ещё раз.
        </UiV2Notice>
      )}
      {failure === "decide" && (
        <UiV2Notice title="Не удалось подтвердить решение" alert>
          Проверь файлы заново и повтори последнее решение.
        </UiV2Notice>
      )}
      {stale && (
        <UiV2Notice
          title={`Расходы ${spendingMonthForm(month, "genitive")} изменились во время разбора файла`}
          alert
        >
          Проверь файлы ещё раз.
        </UiV2Notice>
      )}
      {(stale || failure === "decide") && (
        <Button disabled={busy !== null} onClick={() => void check(true)}>
          Проверить заново
        </Button>
      )}
      {(failure === "readback" || busy === "verify") && (
        <UiV2Notice title="Не удалось подтвердить сохранение" alert>
          <span>
            {receiptNote ||
              "Можно проверить результат загрузки или открыть сохранённые расходы за месяц."}
          </span>
          <span className={styles.actions}>
            <Button disabled={busy !== null} onClick={() => void verifySave()}>
              {busy === "verify" ? "Проверяем сохранение…" : "Проверить сохранение ещё раз"}
            </Button>
            <Link to={monthPath(month)}>Открыть расходы месяца</Link>
          </span>
        </UiV2Notice>
      )}
      {preview && failure !== "readback" && busy !== "verify" && (
        <>
          {lostChoices && (
            <UiV2Notice title="Не все решения перенесены" alert>
              Данные изменились. Проверь операции и автоматические связи перед применением.
            </UiV2Notice>
          )}
          <FormatErrors preview={preview} />
          {preview.sets.length > 0 && (
            <div
              className={busy === "decide" ? styles.faded : undefined}
              aria-busy={busy === "decide"}
            >
              <Section title={previewHeading(month)}>
                <PreviewDetails
                  preview={preview}
                  confirmed={confirmed}
                  setConfirmed={setConfirmed}
                  partial={partial}
                  setPartial={setPartial}
                  onPending={(pending) => void decide({ pending })}
                  disabled={busy !== null || Boolean(needsRecheck)}
                  onSeparate={(expense_entry_id) => {
                    const link = preview.entry_links.find(
                      (item) => item.automatic && item.expense_entry_id === expense_entry_id,
                    );
                    if (!link) return;
                    void decide(
                      { entry_links: [{ expense_entry_id, action: "separate" }] },
                      { separate: link },
                    );
                  }}
                />
              </Section>
            </div>
          )}
          {((exceptions.length > 0 && preview.sets.length > 0) ||
            resolved.length > 0 ||
            manualRows.length > 0) && (
            <Section title="Нужно решить">
              {categories.isError && <UiV2WidgetState retry={() => void categories.refetch()} />}
              <SpendingExceptions
                key={preview.preview_id}
                items={
                  preview.sets.length > 0
                    ? exceptions.filter(
                        (item) => !resolved.some((entry) => entry.item.id === item.id),
                      )
                    : []
                }
                resolved={resolved}
                categories={categories.data ?? []}
                month={month}
                disabled={busy !== null || Boolean(needsRecheck) || !categories.data}
                onResolve={(item, decision) => {
                  const body = decisionBody(item, decision);
                  if (body) void decide(body, { item, decision });
                }}
                extra={
                  manualRows.length ? (
                    <UnreadableRows
                      rows={manualRows}
                      skipped={skipped}
                      disabled={busy !== null || Boolean(needsRecheck)}
                      onSkip={(next) => {
                        void decide({
                          skip_error_lines: next
                            ? manualRows.flatMap((row) =>
                                row.line === undefined ? [] : [row.line],
                              )
                            : [],
                        }).then((ok) => {
                          if (ok) setSkipped(next);
                        });
                      }}
                    />
                  ) : undefined
                }
              />
            </Section>
          )}
          {(preview.sets.length > 0 || manualRows.length > 0) && (
            <div className={styles.saveBar}>
              <div className={styles.actions}>
                <span>
                  <TotalChange preview={preview} />
                </span>
                <div className={styles.actions}>
                  {skipButton || (
                    <Link className="btn btn--secondary" to={monthPath(month)}>
                      Отмена
                    </Link>
                  )}
                  <Button
                    variant="primary"
                    disabled={blocked}
                    onClick={(event) => {
                      if (!history || event.detail <= 1) void apply();
                    }}
                  >
                    {busy === "apply" ? "Применяем…" : "Применить"}
                  </Button>
                </div>
              </div>
              {preview.blocking.needs_removal_confirmation && !confirmed && (
                <p className={sheet.muted}>Подтверди, что операции будут удалены.</p>
              )}
              {preview.blocking.needs_partial_confirmation && !partial && (
                <p className={sheet.muted}>
                  Проверь разницу в остатках Сбера и подтверди частичную выписку.
                </p>
              )}
              {!preview.applicable && manualRows.length > 0 && (
                <p className={sheet.muted}>Подтверди пропуск нечитаемых строк.</p>
              )}
              {preview.applicable && missingManual && (
                <p className={sheet.muted}>Будет применена только выписка</p>
              )}
              {preview.applicable && missingStatement && (
                <p className={sheet.muted}>Будет применён только ручной файл</p>
              )}
              {deferred > 0 && (
                <p className={sheet.muted}>
                  {deferred}{" "}
                  {pluralRu(deferred, ["решение отложено", "решения отложены", "решений отложено"])}{" "}
                  — их можно принять позже на экране „Расходы“.
                </p>
              )}
            </div>
          )}
        </>
      )}
    </>
  );
}

function UploadSession({ month }: { month: string }) {
  const [, setParams] = useSearchParams();
  const [historyFiles, setHistoryFiles] = useState<File[]>([]);
  return historyFiles.length ? (
    <SpendingHistoryImport files={historyFiles} reset={() => setHistoryFiles([])}>
      {(active, history) => <Upload key={history.id} month={active} history={history} />}
    </SpendingHistoryImport>
  ) : (
    <Upload
      month={month}
      changeMonth={(next) => setParams({ month: next })}
      startHistory={setHistoryFiles}
    />
  );
}

export default function SpendingImportPage() {
  const [params] = useSearchParams();
  const { selection } = useIntake();
  const requested = params.get("month");
  const month = requested ?? shiftMonth(currentMonth(), -1);
  const valid = validMonth(month) && params.getAll("month").length <= 1;
  const review = params.get("review") === "1";
  const back = useDiaryReturn(month);
  return (
    <UiV2Shell
      showRefresh={false}
      header={
        <div className={`${styles.actions} ${styles.screenHeader}`}>
          <h1>Загрузка расходов</h1>
          {selection && selection.month === month && (
            <Link to={"/v2/close?month=" + selection.id}>← К сверке месяца</Link>
          )}
          <Link to={valid ? back.to : "/v2/spending"} state={back.state}>
            {back.review ? "← К разбору" : "← К расходам"}
          </Link>
        </div>
      }
    >
      <div className={sheet.sheet}>
        {!valid ? (
          <>
            <UiV2WidgetState title="Такого месяца нет" />
            <Link to={importPath(shiftMonth(currentMonth(), -1))}>К последнему месяцу</Link>
          </>
        ) : review ? (
          <SavedReview key={month} month={month} />
        ) : (
          <UploadSession key={month} month={month} />
        )}
      </div>
    </UiV2Shell>
  );
}
