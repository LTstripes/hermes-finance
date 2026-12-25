import { type UseQueryResult, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useSearchParams } from "react-router";
import { createBackup, listBackups, restoreBackup } from "../api/backups";
import { discardComparison, selectComparison, selectedComparison } from "../api/benchmark";
import { ApiClientError, type ApiDownload, formatApiError } from "../api/client";
import {
  downloadAiAnalysisBundleJson,
  downloadAiAnalysisBundleMarkdown,
  downloadAiFinancialReviewJson,
  downloadAiReviewsZip,
  downloadAiSpendingReviewJson,
  downloadJsonReport,
  downloadMarkdownReport,
  getSpendingReviewPeriod,
} from "../api/exports";
import { listMonths } from "../api/months";
import type { BackupMetadata, ReportingMonth, RestoreResponse } from "../api/types";
import { MyBrokerImportPanel } from "../components/MyBrokerImportPanel";
import { brokerOriginalSession } from "../components/month-close/brokerOriginalSession";
import {
  Button,
  ButtonLink,
  ConfirmDialog,
  OverflowMenu,
  OverflowMenuItem,
} from "../components/ui";
import { triggerDownload } from "../lib/download";
import { formatDate, formatMonth, formatMonthKey } from "../lib/format";
import { labelOf, MONTH_STATUS_LABELS } from "../lib/labels";
import { queryKeys } from "../queryClient";
import { BondReference } from "./BondReference";
import { latestClosedMonth, sortReportingMonths } from "./monthSelection";
import styles from "./UiV2DataFiles.module.css";
import {
  DataMonthContext,
  type DataMonthResolution,
  resolveDataMonth,
  UiV2DataFrame,
} from "./UiV2DataShell";
import { isQueryReady, UiV2Loading, UiV2Notice } from "./UiV2StateBlocks";

type ExportMonthResolution = DataMonthResolution | { kind: "no-closed" };

type MonthExportFormat = "markdown" | "json";
type DownloadKind =
  | "ai-review"
  | "ai-overview"
  | "ai-pair"
  | "ai-spending"
  | "month-markdown"
  | "month-json"
  | "bundle-markdown"
  | "bundle-json";
type DownloadNotice = { kind: DownloadKind; tone: "success" | "error" | "muted"; text: string };
type RestoreErrorKind = "confirmed" | "unknown";
const CONFIRMED_RESTORE_FAILURE_CODES = new Set([
  "bad_request",
  "conflict",
  "not_found",
  "unprocessable",
]);

function prependUnique(items: BackupMetadata[], item: BackupMetadata): BackupMetadata[] {
  return [item, ...items.filter((current) => current.id !== item.id)];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isBackupMetadata(value: unknown): value is BackupMetadata {
  if (!isRecord(value)) return false;
  const sourceDatabase = value.source_database;
  return (
    typeof value.id === "string" &&
    typeof value.name === "string" &&
    typeof value.created_at === "string" &&
    typeof value.size_bytes === "number" &&
    Number.isFinite(value.size_bytes) &&
    isRecord(sourceDatabase) &&
    typeof sourceDatabase.name === "string" &&
    typeof sourceDatabase.size_bytes === "number" &&
    Number.isFinite(sourceDatabase.size_bytes)
  );
}

function isRestoreResponse(value: unknown): value is RestoreResponse {
  return (
    isRecord(value) &&
    isBackupMetadata(value.restored_backup) &&
    isBackupMetadata(value.pre_restore_backup)
  );
}

function isConfirmedRestoreFailure(error: unknown): error is ApiClientError {
  return error instanceof ApiClientError && CONFIRMED_RESTORE_FAILURE_CODES.has(error.code);
}

const sizeNumber = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });

function formatBackupSize(bytes: number) {
  const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${sizeNumber.format(value)} ${units[unit]}`;
}

function BackupMetadataList({ backup }: { backup: BackupMetadata }) {
  return (
    <dl className={styles.metadataGrid}>
      <div>
        <dt>Создана</dt>
        <dd>
          <time dateTime={backup.created_at}>{formatDate(backup.created_at)}</time>
        </dd>
      </div>
      <div>
        <dt>Размер</dt>
        <dd title={`${backup.size_bytes} Б`}>{formatBackupSize(backup.size_bytes)}</dd>
      </div>
      <div>
        <dt>Исходная база</dt>
        <dd>{backup.source_database.name}</dd>
      </div>
    </dl>
  );
}

function RestoreEvidence({ backup }: { backup: BackupMetadata }) {
  return (
    <section
      aria-labelledby="pre-restore-evidence-title"
      className={styles.evidence}
      data-testid="pre-restore-evidence"
    >
      <div className={styles.evidenceHeader}>
        <div>
          <p className={styles.kicker}>Проверка перед восстановлением</p>
          <h3 id="pre-restore-evidence-title">Текущая база сохранена перед восстановлением</h3>
        </div>
        <span className={styles.recommendationBadge}>Подтверждено системой</span>
      </div>
      <p>
        Это точные сведения о копии, которую система создала до замены базы. Сохрани их как
        подтверждение безопасного восстановления.
      </p>
      <p className={styles.backupName}>{backup.name}</p>
      <BackupMetadataList backup={backup} />
    </section>
  );
}

function MonthExportState({
  monthsQuery,
  resolution,
  selectedMonth,
  params,
  setParams,
  downloadKind,
  onDownload,
  disabled,
}: {
  monthsQuery: UseQueryResult<ReportingMonth[]>;
  resolution: ExportMonthResolution;
  selectedMonth: ReportingMonth | null;
  params: URLSearchParams;
  setParams: ReturnType<typeof useSearchParams>[1];
  downloadKind: DownloadKind | null;
  onDownload: (format: MonthExportFormat) => void;
  disabled: boolean;
}) {
  if (monthsQuery.isError) {
    return (
      <UiV2Notice
        title="Не удалось загрузить отчётные месяцы"
        retry={() => void monthsQuery.refetch()}
      >
        Экспорт по месяцу скрыт, пока локальный список не подтверждён.
      </UiV2Notice>
    );
  }

  if (!isQueryReady(monthsQuery)) {
    return <UiV2Loading label="Проверяем доступные отчётные месяцы…" />;
  }

  if (resolution.kind === "invalid") {
    return (
      <UiV2Notice title="Некорректный параметр месяца">
        Выбор месяца должен содержать один положительный идентификатор. Числа не показаны — без
        тихой подмены.
      </UiV2Notice>
    );
  }

  if (resolution.kind === "missing") {
    return (
      <UiV2Notice title="Месяц не найден">
        Запрошенный отчётный месяц отсутствует. Экспорт не переключён на другой месяц.
      </UiV2Notice>
    );
  }

  if (resolution.kind === "empty") {
    return (
      <div className={styles.empty} data-testid="files-no-months">
        <strong>Нет отчётных месяцев</strong>
        Сначала создай хотя бы один отчётный месяц. Экспорт полной истории и локальные копии базы
        остаются отдельными операциями.
        <div className={styles.buttonRow}>
          <ButtonLink className={styles.secondaryButton} to="/v2/data/months" variant="secondary">
            Открыть месяцы →
          </ButtonLink>
        </div>
      </div>
    );
  }

  if (resolution.kind !== "ready" && resolution.kind !== "no-closed") return null;

  function selectMonth(id: string) {
    const next = new URLSearchParams(params);
    next.set("month", id);
    setParams(next, { replace: true });
  }

  return (
    <>
      {resolution.kind === "ready" && selectedMonth ? (
        <DataMonthContext automatic={resolution.automatic} month={selectedMonth} />
      ) : (
        <p className={styles.muted}>Закрытых месяцев пока нет. Выбери месяц для отчёта.</p>
      )}
      <div className={styles.monthToolbar}>
        <div className={styles.field}>
          <label htmlFor="files-export-month">Месяц отчёта</label>
          <select
            className={styles.monthSelect}
            id="files-export-month"
            onChange={(event) => selectMonth(event.currentTarget.value)}
            value={selectedMonth?.id ?? ""}
          >
            <option disabled value="">
              Выбери месяц
            </option>
            {(monthsQuery.data ?? []).map((month) => (
              <option key={month.id} value={month.id}>
                {formatMonth(month.year, month.month)} ·{" "}
                {labelOf(MONTH_STATUS_LABELS, month.status)}
              </option>
            ))}
          </select>
        </div>
      </div>
      <div className={styles.buttonRow}>
        <Button
          variant="primary"
          disabled={disabled || selectedMonth === null}
          onClick={() => onDownload("markdown")}
        >
          {downloadKind === "month-markdown" ? "Готовим Markdown…" : "Скачать Markdown"}
        </Button>
        <Button
          variant="secondary"
          disabled={disabled || selectedMonth === null}
          onClick={() => onDownload("json")}
        >
          {downloadKind === "month-json" ? "Готовим JSON…" : "Скачать JSON"}
        </Button>
      </div>
    </>
  );
}

export default function UiV2DataFilesPage() {
  const [params, setParams] = useSearchParams();
  const { hash } = useLocation();
  useEffect(() => {
    if (hash !== "#files-backups-title" && hash !== "#files-exports-title") return;
    const heading = document.getElementById(hash.slice(1));
    heading?.focus({ preventScroll: true });
    heading?.scrollIntoView({ block: "start" });
  }, [hash]);
  const queryClient = useQueryClient();
  const [comparison, setComparison] = useState(selectedComparison);
  const [comparisonWarning, setComparisonWarning] = useState("");
  const [includeComparison, setIncludeComparison] = useState(true);
  useEffect(() => {
    function changed() {
      if (!comparison || selectedComparison() === comparison) return;
      discardComparison(comparison);
      setComparison(selectedComparison());
      if (includeComparison)
        setComparisonWarning(
          "Ряд индекса изменился. Для добавления сравнения повтори расчёт в Доходности.",
        );
    }
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, [comparison, includeComparison]);
  const [includeAiPurchases, setIncludeAiPurchases] = useState(false);
  const [detailedReference, setDetailedReference] = useState(false);
  const [downloadKind, setDownloadKind] = useState<DownloadKind | null>(null);
  const [notice, setNotice] = useState<DownloadNotice | null>(null);
  const pendingDownload = useRef<AbortController | null>(null);
  useEffect(() => () => pendingDownload.current?.abort(), []);
  const [creatingBackup, setCreatingBackup] = useState(false);
  const [proofPending, setProofPending] = useState(false);
  const [backupError, setBackupError] = useState<string | null>(null);
  const [backupSuccess, setBackupSuccess] = useState<string | null>(null);
  const [restoreCandidate, setRestoreCandidate] = useState<BackupMetadata | null>(null);
  const [restoringBackupId, setRestoringBackupId] = useState<string | null>(null);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [restoreErrorKind, setRestoreErrorKind] = useState<RestoreErrorKind | null>(null);
  const [restoreSuccess, setRestoreSuccess] = useState<string | null>(null);
  const [preRestoreEvidence, setPreRestoreEvidence] = useState<BackupMetadata | null>(null);
  const restoreTriggerRef = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (restoreCandidate === null) restoreTriggerRef.current?.focus();
  }, [restoreCandidate]);
  const mutationInFlightRef = useRef<"create" | "restore" | null>(null);

  const monthsQuery = useQuery({
    queryKey: queryKeys.months,
    queryFn: ({ signal }) => listMonths(signal),
  });
  const backupsQuery = useQuery({
    queryKey: queryKeys.backups,
    queryFn: ({ signal }) => listBackups(signal),
  });
  const months = useMemo(() => sortReportingMonths(monthsQuery.data ?? []), [monthsQuery.data]);
  const monthParams = params.getAll("month");
  const closedMonth = latestClosedMonth(months);
  const overviewMonth = isQueryReady(monthsQuery) ? (closedMonth ?? months[0]) : undefined;
  const periodQuery = useQuery({
    queryKey: ["spending", "export-period"],
    queryFn: ({ signal }) => getSpendingReviewPeriod(signal),
    staleTime: 0,
    retry: false,
  });
  const period =
    isQueryReady(periodQuery) && !periodQuery.isFetching ? periodQuery.data : undefined;
  const resolution: ExportMonthResolution =
    isQueryReady(monthsQuery) && monthParams.length === 0 && months.length > 0
      ? closedMonth
        ? { kind: "ready", month: closedMonth, automatic: true }
        : { kind: "no-closed" }
      : resolveDataMonth(monthParams, months, isQueryReady(monthsQuery));
  const selectedMonth = resolution.kind === "ready" ? resolution.month : null;

  const downloadsDisabled =
    downloadKind !== null || restoreCandidate !== null || restoringBackupId !== null;

  function downloadNotice(...kinds: DownloadKind[]) {
    if (!notice || !kinds.includes(notice.kind)) return null;
    return (
      <div className={styles[notice.tone]} role={notice.tone === "error" ? "alert" : "status"}>
        {notice.text}
      </div>
    );
  }

  async function download(
    kind: DownloadKind,
    request: (signal: AbortSignal) => Promise<ApiDownload>,
  ) {
    if (downloadsDisabled || pendingDownload.current) return;
    const controller = new AbortController();
    pendingDownload.current = controller;
    setDownloadKind(kind);
    setNotice(null);
    try {
      const file = await request(controller.signal);
      if (controller.signal.aborted) return;
      triggerDownload(file.blob, file.filename);
      setNotice({ kind, tone: "success", text: `Файл ${file.filename} скачан.` });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (
        (kind === "ai-spending" || kind === "ai-pair" || kind === "ai-overview") &&
        error instanceof ApiClientError &&
        error.status === 404 &&
        error.code === "not_found" &&
        error.message === "no_spending_history"
      ) {
        setNotice({
          kind,
          tone: "muted",
          text: "Данных пока нет. Загрузи файл в разделе «Расходы» или добавь траты в отчёт за месяц.",
        });
      } else {
        setNotice({
          kind,
          tone: "error",
          text:
            kind === "ai-spending"
              ? "Не удалось скачать расходы. Попробуй ещё раз."
              : formatApiError(error),
        });
      }
    } finally {
      pendingDownload.current = null;
      setDownloadKind(null);
    }
  }

  function downloadMonth(format: MonthExportFormat) {
    if (selectedMonth === null) return;
    const request = format === "markdown" ? downloadMarkdownReport : downloadJsonReport;
    return download(`month-${format}`, (signal) => request(selectedMonth.id, signal));
  }

  async function requestAiReview(
    signal: AbortSignal,
    mode: "single" | "overview" | "full" = "single",
  ) {
    const paired = mode !== "single";
    const requestReport = (selection?: Parameters<typeof downloadAiReviewsZip>[2]) =>
      paired
        ? downloadAiReviewsZip(
            mode === "full",
            signal,
            selection,
            detailedReference,
            mode === "overview",
          )
        : downloadAiFinancialReviewJson(includeAiPurchases, signal, selection, detailedReference);
    if (comparison) setComparisonWarning("");
    const requested = includeComparison ? comparison : null;
    let file: ApiDownload | undefined;
    let stale = false;
    if (requested && requested === selectedComparison()) {
      try {
        file = await requestReport(requested.selection);
      } catch (error) {
        if (
          signal.aborted ||
          (paired &&
            !(
              error instanceof ApiClientError &&
              error.status === 409 &&
              error.message === "benchmark_changed"
            ))
        )
          throw error;
        stale =
          error instanceof ApiClientError &&
          error.status === 409 &&
          error.code === "conflict" &&
          error.message === "benchmark_changed";
      }
    }
    if (requested && (stale || requested !== selectedComparison())) {
      discardComparison(requested);
      setComparison(selectedComparison());
      file = undefined;
    }
    if (!file) {
      file = await requestReport();
      if (requested) {
        setComparisonWarning(
          selectedComparison()
            ? "Не удалось включить сравнение. Отчёт скачан без него. Попробуй выгрузить ещё раз."
            : "Сравнение не удалось подтвердить. Отчёт скачан без него. Повтори расчёт в Доходности.",
        );
      }
    }
    return file;
  }

  async function handleCreateBackup() {
    if (
      mutationInFlightRef.current !== null ||
      creatingBackup ||
      restoringBackupId !== null ||
      restoreCandidate !== null
    ) {
      return;
    }
    mutationInFlightRef.current = "create";
    setCreatingBackup(true);
    setBackupError(null);
    setBackupSuccess(null);
    setRestoreError(null);
    try {
      const backup = await createBackup();
      queryClient.setQueryData<BackupMetadata[]>(queryKeys.backups, (current) =>
        prependUnique(current ?? [], backup),
      );
      setBackupSuccess(`Резервная копия ${backup.name} создана.`);
    } catch (error) {
      setBackupError(formatApiError(error));
    } finally {
      if (mutationInFlightRef.current === "create") {
        mutationInFlightRef.current = null;
      }
      setCreatingBackup(false);
    }
  }

  async function handleRestore() {
    if (
      proofPending ||
      restoreCandidate === null ||
      pendingDownload.current ||
      mutationInFlightRef.current !== null ||
      creatingBackup ||
      restoringBackupId !== null
    ) {
      return;
    }
    const candidate = restoreCandidate;
    setNotice(null);
    selectComparison(null);
    setComparison(null);
    setComparisonWarning("");
    mutationInFlightRef.current = "restore";
    setRestoringBackupId(candidate.id);
    setRestoreError(null);
    setRestoreErrorKind(null);
    setRestoreSuccess(null);
    setPreRestoreEvidence(null);
    setBackupError(null);
    try {
      brokerOriginalSession(queryClient).clear();
      const result: unknown = await restoreBackup(candidate.id);
      if (!isRestoreResponse(result)) {
        throw new Error("Restore response payload is missing or malformed");
      }
      queryClient.setQueryData<BackupMetadata[]>(queryKeys.backups, (current) =>
        prependUnique(
          prependUnique(current ?? [], result.pre_restore_backup),
          result.restored_backup,
        ),
      );
      await queryClient.invalidateQueries();
      setPreRestoreEvidence(result.pre_restore_backup);
      setRestoreCandidate(null);
      setRestoreSuccess(`База восстановлена из ${result.restored_backup.name}.`);
    } catch (error) {
      if (!isConfirmedRestoreFailure(error)) {
        await queryClient.invalidateQueries().catch(() => undefined);
        setRestoreErrorKind("unknown");
        setRestoreError(
          "Результат восстановления не подтверждён. Состояние данных обновлено; сначала проверь его вручную.",
        );
        setRestoreCandidate(null);
      } else {
        setRestoreErrorKind("confirmed");
        setRestoreError(formatApiError(error));
      }
    } finally {
      if (mutationInFlightRef.current === "restore") {
        mutationInFlightRef.current = null;
      }
      setRestoringBackupId(null);
    }
  }

  const backupList = [...(backupsQuery.data ?? [])].sort(
    (a, b) => Date.parse(b.created_at) - Date.parse(a.created_at),
  );
  function backupActions(backup: BackupMetadata) {
    return (
      <div
        onFocusCapture={(event) => {
          if (
            event.target instanceof HTMLButtonElement &&
            event.target.getAttribute("aria-haspopup") === "menu"
          ) {
            restoreTriggerRef.current = event.target;
          }
        }}
      >
        <OverflowMenu label={`Действия с копией ${backup.name}`}>
          <OverflowMenuItem
            danger
            aria-label={`Восстановить резервную копию ${backup.name}`}
            disabled={
              proofPending || creatingBackup || restoringBackupId !== null || downloadKind !== null
            }
            onClick={() => {
              if (
                proofPending ||
                pendingDownload.current ||
                mutationInFlightRef.current !== null ||
                creatingBackup ||
                restoringBackupId !== null
              ) {
                return;
              }
              setRestoreError(null);
              setRestoreErrorKind(null);
              setRestoreSuccess(null);
              setRestoreCandidate(backup);
            }}
          >
            Восстановить…
          </OverflowMenuItem>
        </OverflowMenu>
      </div>
    );
  }
  const [latestBackup, ...olderBackups] = backupList;
  const noBackups = isQueryReady(backupsQuery) && backupList.length === 0;
  const filesBusy = !isQueryReady(monthsQuery) || !isQueryReady(backupsQuery);

  return (
    <UiV2DataFrame
      active="files"
      busy={filesBusy}
      monthId={selectedMonth?.id}
      subtitle="Сохрани копию базы или скачай отчёт."
      title="Экспорт и копии"
    >
      <div className={styles.surfaceStack} data-testid="data-files-page">
        <section
          aria-labelledby="files-backups-title"
          className={`${styles.surface} ${noBackups ? styles.backupWarning : ""}`}
          data-testid="files-backups"
        >
          <header className={styles.surfaceHeader}>
            <div>
              <h2 id="files-backups-title" tabIndex={-1}>
                Резервная копия
              </h2>
              {noBackups ? (
                <p data-testid="files-no-backups">
                  Резервных копий пока нет. Создай первую, чтобы сохранить данные.
                </p>
              ) : isQueryReady(backupsQuery) && latestBackup ? (
                <>
                  <p className={styles.latestBackup}>
                    Последняя —{" "}
                    <time dateTime={latestBackup.created_at}>
                      {formatDate(latestBackup.created_at)}
                    </time>
                    {" · "}
                    <span title={`${latestBackup.size_bytes} Б`}>
                      {formatBackupSize(latestBackup.size_bytes)}
                    </span>
                  </p>
                  <p
                    className={styles.backupName}
                    title={`Исходная база: ${latestBackup.source_database.name}`}
                  >
                    {latestBackup.name}
                  </p>
                </>
              ) : null}
            </div>
            <div className={styles.backupHeaderAction}>
              {isQueryReady(backupsQuery) && latestBackup ? backupActions(latestBackup) : null}
              <Button
                variant={noBackups ? "primary" : "secondary"}
                disabled={creatingBackup || restoringBackupId !== null}
                onClick={() => void handleCreateBackup()}
              >
                {creatingBackup ? "Создаём резервную копию…" : "Создать копию"}
              </Button>
            </div>
          </header>

          {backupError ? (
            <div className={styles.error} role="alert">
              {backupError}
            </div>
          ) : null}
          {backupSuccess ? (
            <div className={styles.success} role="status">
              {backupSuccess}
            </div>
          ) : null}
          {restoreError ? (
            <div className={styles.error} role="alert">
              {restoreErrorKind === "unknown"
                ? restoreError
                : `Восстановление не выполнено: ${restoreError}`}
            </div>
          ) : null}
          {restoreSuccess ? (
            <div className={styles.success} role="status">
              {restoreSuccess}
            </div>
          ) : null}
          {preRestoreEvidence ? <RestoreEvidence backup={preRestoreEvidence} /> : null}

          {backupsQuery.isError ? (
            <UiV2Notice
              title="Не удалось загрузить резервные копии"
              retry={() => void backupsQuery.refetch()}
            >
              Список скрыт, пока локальное хранилище не подтверждено.
            </UiV2Notice>
          ) : !isQueryReady(backupsQuery) ? (
            <UiV2Loading label="Загружаем список резервных копий…" />
          ) : olderBackups.length === 0 ? null : (
            <details className={styles.backupHistory}>
              <summary>Предыдущие копии ({olderBackups.length})</summary>
              <table className={styles.backupTable} aria-label="Резервные копии">
                <thead>
                  <tr>
                    <th scope="col">Создана</th>
                    <th scope="col">Копия</th>
                    <th scope="col" className={styles.size}>
                      Размер
                    </th>
                    <th scope="col">
                      <span className={styles.muted}>Действия</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {olderBackups.map((backup) => (
                    <tr key={backup.id}>
                      <td>
                        <time dateTime={backup.created_at}>{formatDate(backup.created_at)}</time>
                      </td>
                      <td
                        className={styles.backupName}
                        title={`Исходная база: ${backup.source_database.name}`}
                      >
                        {backup.name}
                      </td>
                      <td className={styles.size} title={`${backup.size_bytes} Б`}>
                        {formatBackupSize(backup.size_bytes)}
                      </td>
                      <td>{backupActions(backup)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          )}
        </section>

        <section
          aria-labelledby="files-exports-title"
          className={styles.surface}
          data-testid="files-exports"
        >
          <div className={styles.cardGrid}>
            <article className={`${styles.card} ${styles.cardRecommended}`}>
              <h2 id="files-exports-title" tabIndex={-1}>
                Отчёты для AI
              </h2>
              {overviewMonth && (
                <BondReference
                  key={overviewMonth.id}
                  monthId={overviewMonth.id}
                  months={months}
                  restoring={restoringBackupId !== null}
                  onProofPendingChange={setProofPending}
                />
              )}
              <div className={styles.warning} role="note">
                Оба файла содержат финансовые данные. Приложение создаёт их локально и никуда не
                отправляет.
              </div>
              <div className={styles.pairs}>
                <div>
                  <Button
                    variant="primary"
                    disabled={downloadsDisabled}
                    onClick={() =>
                      void download("ai-overview", (signal) => requestAiReview(signal, "overview"))
                    }
                  >
                    {downloadKind === "ai-overview" ? "Готовим обзор…" : "Краткая пара"}
                  </Button>
                  <p>Итоги по месяцам, капитал, доходность, крупные траты и пробелы в данных.</p>
                </div>
                <div>
                  <Button
                    variant="secondary"
                    disabled={downloadsDisabled}
                    onClick={() =>
                      void download("ai-pair", (signal) => requestAiReview(signal, "full"))
                    }
                  >
                    {downloadKind === "ai-pair" ? "Готовим полную пару…" : "Полная пара"}
                  </Button>
                  <p>
                    Для сверки до операций. Включает дневник расходов, сделки и историю покупок
                    бумаг.
                  </p>
                </div>
              </div>
              <p className={styles.pairHint}>
                В каждом ZIP два JSON с общей датой, номером пары и инструкциями. Для анализа возьми
                оба файла из одного архива.
              </p>
              {downloadNotice("ai-overview")}
              {downloadNotice("ai-pair")}
              <div className={styles.reviews}>
                <section aria-labelledby="financial-review-title">
                  <div>
                    <h3 id="financial-review-title">Финансовый обзор</h3>
                    {overviewMonth && (
                      <p>
                        <strong>На {formatDate(overviewMonth.snapshot_date)}</strong> ·{" "}
                        {closedMonth ? "последний закрытый месяц" : "черновик"}
                      </p>
                    )}
                    <p>
                      Капитал и портфель в динамике, краткий бюджет, пассивный доход, цели, долги,
                      недвижимость и будущие выплаты.
                    </p>
                    {comparisonWarning && <p role="alert">{comparisonWarning}</p>}
                    <div className={styles.reviewOptions}>
                      <label>
                        <input
                          type="checkbox"
                          checked={includeAiPurchases}
                          disabled={downloadsDisabled}
                          onChange={(event) => setIncludeAiPurchases(event.target.checked)}
                        />
                        <span>Включить историю покупок бумаг</span>
                      </label>
                      <label>
                        <input
                          type="checkbox"
                          checked={detailedReference}
                          disabled={downloadsDisabled}
                          onChange={(e) => setDetailedReference(e.target.checked)}
                        />{" "}
                        <span>Подробный справочник и даты проверки каждого поля</span>
                      </label>
                      {comparison && (
                        <label>
                          <input
                            type="checkbox"
                            checked={includeComparison}
                            disabled={downloadsDisabled}
                            onChange={(e) => setIncludeComparison(e.target.checked)}
                          />
                          <span>Включить сравнение с индексом · {comparison.label}</span>
                        </label>
                      )}
                    </div>
                  </div>
                  <div className={styles.buttonRow}>
                    <Button
                      variant="secondary"
                      disabled={downloadsDisabled}
                      onClick={() => void download("ai-review", requestAiReview)}
                    >
                      {downloadKind === "ai-review" ? "Готовим отчёт…" : "Выгрузить отчёт для AI"}
                    </Button>
                  </div>
                  {downloadNotice("ai-review")}
                </section>
                <section aria-labelledby="spending-review-title">
                  <div>
                    <h3 id="spending-review-title">Расходы за все годы</h3>
                    {period?.last && period.first ? (
                      <p>
                        <strong>
                          {formatMonthKey(period.first)}
                          {period.last !== period.first && ` — ${formatMonthKey(period.last)}`}
                        </strong>{" "}
                        · {period.months} мес.
                        {overviewMonth &&
                          overviewMonth.snapshot_date.slice(0, 7) !== period.last &&
                          " Отчёты заканчиваются в разные месяцы."}
                      </p>
                    ) : period ? (
                      <p>Пока нет истории расходов.</p>
                    ) : periodQuery.isError ? (
                      <p>Не удалось уточнить период расходов.</p>
                    ) : null}
                    <p>
                      Суммы по месяцам, возвраты, пробелы и крупные покупки. Категории получают
                      нейтральные названия или номера. Описания и реквизиты в файл не входят.
                    </p>
                  </div>
                  <div className={styles.buttonRow}>
                    <Button
                      variant="secondary"
                      disabled={downloadsDisabled}
                      onClick={() => void download("ai-spending", downloadAiSpendingReviewJson)}
                    >
                      {downloadKind === "ai-spending"
                        ? "Готовим расходы…"
                        : "Скачать расходы (JSON)"}
                    </Button>
                  </div>
                  {downloadNotice("ai-spending")}
                </section>
              </div>
            </article>

            <article className={styles.card} data-testid="month-exports">
              <h2>Отчёт одного месяца</h2>
              <p>
                Скачай существующие Markdown или JSON отчёты для явно выбранного отчётного месяца.
              </p>
              <MonthExportState
                disabled={downloadsDisabled}
                downloadKind={downloadKind}
                monthsQuery={monthsQuery}
                onDownload={(format) => void downloadMonth(format)}
                params={params}
                resolution={resolution}
                selectedMonth={selectedMonth}
                setParams={setParams}
              />
              {downloadNotice("month-markdown", "month-json")}
            </article>
          </div>

          <details className={styles.technicalDisclosure}>
            <summary>Технические выгрузки</summary>
            <div className={styles.technicalContent}>
              <section className={styles.technicalCard}>
                <p className={styles.kicker}>Дополнительный технический раздел</p>
                <h3>Пакет для AI-анализа</h3>
                <p>
                  Полная доступная история и коды причин для проверки AI-контракта. Это локальный
                  файл; перед ручной передачей проверь его состав.
                </p>
                <div className={styles.buttonRow}>
                  <Button
                    variant="primary"
                    disabled={downloadsDisabled}
                    onClick={() => void download("bundle-json", downloadAiAnalysisBundleJson)}
                  >
                    {downloadKind === "bundle-json"
                      ? "Готовим JSON…"
                      : "Скачать пакет анализа (JSON)"}
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={downloadsDisabled}
                    onClick={() =>
                      void download("bundle-markdown", downloadAiAnalysisBundleMarkdown)
                    }
                  >
                    {downloadKind === "bundle-markdown"
                      ? "Готовим Markdown…"
                      : "Скачать Markdown-компаньон"}
                  </Button>
                </div>
                {downloadNotice("bundle-markdown", "bundle-json")}
              </section>
              <MyBrokerImportPanel />
            </div>
          </details>
        </section>
      </div>

      <ConfirmDialog
        busy={restoringBackupId !== null}
        danger
        description={
          restoreCandidate === null
            ? ""
            : `Выбрана копия: ${restoreCandidate.name}. Текущая локальная база будет заменена этой копией. Все изменения, внесённые после создания выбранной копии, будут потеряны. Это необратимое действие; перед заменой система сохранит копию текущей базы.`
        }
        onCancel={() => {
          if (restoringBackupId === null) setRestoreCandidate(null);
        }}
        onConfirm={() => void handleRestore()}
        open={restoreCandidate !== null}
        title="Восстановить базу?"
        confirmLabel="Восстановить"
      />
    </UiV2DataFrame>
  );
}
