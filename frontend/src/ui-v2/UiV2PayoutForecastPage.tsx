import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { listAccounts } from "../api/accounts";
import { formatApiError } from "../api/client";
import { listExpectedFlows } from "../api/expectedFlows";
import { getInstrumentMapping } from "../api/instrumentMappings";
import { listInstruments } from "../api/instruments";
import { getCloseReadiness, getMonth, listMonths } from "../api/months";
import {
  applyPayouts,
  getPayoutRefreshStatus,
  listPayoutCalendar,
  type PayoutApplyResult,
  type PayoutApplySelection,
  type PayoutBatchPreview,
  type PayoutCalendarMonth,
  type PayoutContextRequest,
  type PayoutPreview,
  type PayoutRefreshStatus,
  previewPayouts,
  previewPayoutsBatch,
} from "../api/payouts";
import { listPositions } from "../api/positions";
import type {
  Account,
  ExpectedFlow,
  Instrument,
  InstrumentMarketMapping,
  PositionSnapshot,
  ReportingMonth,
} from "../api/types";
import {
  type MonthlyCloseReturnContext,
  monthlyCloseReturnPath,
  parseMonthlyCloseReturnContext,
  withMonthlyCloseReturn,
  withSelectedReturnMonth,
} from "../components/month-close/navigation";
import type { AlfaStatementTransientOutcome } from "../components/month-close/statementOutcome";
import {
  TInvestBatchItemStatus,
  TInvestBatchSummary,
  TInvestPayoutApplySummary,
} from "../components/month-close/TInvestStepSummary";
import { PayoutPreviewPanel } from "../components/PayoutPreviewPanel";
import {
  Badge,
  Button,
  ConfirmDialog,
  EmptyState,
  Field,
  LoadingState,
  Panel,
  Select,
} from "../components/ui";
import { formatDate, formatMonth, formatQuantity } from "../lib/format";
import { INSTRUMENT_TYPE_LABELS, labelOf, MONTH_STATUS_LABELS } from "../lib/labels";
import { reasonCopy } from "../lib/reasonCopy";
import { queryKeys } from "../queryClient";
import { MonthDraftPayouts } from "./MonthDraftPayouts";
import { latestClosedMonth, resolveMonthSelection } from "./monthSelection";
import { calendarTotal, PayoutCalendar } from "./PayoutCalendar";
import { payoutLink, payoutSelection, payoutVersion, type PayoutSelection } from "./payoutPeriod";
import { PayoutPeriodControls } from "./PayoutPeriodControls";
import {
  executePayoutSelection,
  type FrozenPayoutGroup,
  isPayoutExecutionActive,
  type PayoutExecutionResult,
} from "./payoutExecution";
import { DataMonthContext } from "./UiV2DataShell";
import { ReportHeader, ReportMonthSelect } from "./ReportMonthSelect";
import { UiV2Shell } from "./UiV2Shell";
import { IncomeTabs } from "./IncomeTabs";
import styles from "./UiV2PayoutForecast.module.css";
import { isQueryReady, UiV2Loading, UiV2Notice } from "./UiV2StateBlocks";
import { UiV2StatementImportSection } from "./UiV2StatementImportSection";

const PAYOUT_OUTCOME_LABELS: Record<PayoutExecutionResult["outcome"], string> = {
  CONFIRMED: "Сохранение подтверждено",
  APPLIED_UNVERIFIED: "Сохранение не подтверждено",
  REJECTED_NO_WRITE: "Отклонено без сохранения",
  STALE_NO_WRITE: "Данные устарели, запрос не отправлен",
  UNKNOWN: "Результат неизвестен",
  NOT_SENT: "Запрос не отправлен",
  ALREADY_PRESENT: "Уже сохранено",
};

const STALE_APPLY_MESSAGE = "Параметры изменились. Обнови предпросмотр.";

const IDENTITY_MISMATCH_MESSAGE = "Предпросмотр не соответствует выбранной позиции. Обнови его.";

const UNCONFIRMED_READBACK_MESSAGE =
  "Применённые выплаты не подтверждены повторной загрузкой. Успех не показан.";

type PendingApply = {
  payload: PayoutContextRequest;
  rows: PayoutApplySelection[];
  previewMonthId: number;
  previewVersion: string;
  batchPreviewId: number | null;
};

function isExactSinglePreview(
  value: PayoutPreview,
  monthId: number,
  payload: PayoutContextRequest,
): boolean {
  return (
    value.reporting_month_id === monthId &&
    value.account_id === payload.account_id &&
    value.instrument_id === payload.instrument_id &&
    value.position_snapshot_id === payload.position_snapshot_id &&
    value.rows.every(
      (row) =>
        row.reporting_month_id === monthId &&
        row.account_id === payload.account_id &&
        row.instrument_id === payload.instrument_id &&
        row.position_snapshot_id === payload.position_snapshot_id &&
        row.provider === value.provider &&
        row.instrument_uid === value.instrument_uid,
    )
  );
}

function isConsistentBatchItem(
  item: PayoutBatchPreview["items"][number],
  monthId: number,
  positions: PositionSnapshot[],
  requestedIds?: number[],
): boolean {
  if (requestedIds && !requestedIds.includes(item.position_snapshot_id)) return false;
  const position = positions.find((row) => row.id === item.position_snapshot_id);
  if (!position || position.reporting_month_id !== monthId) return false;
  if (position.account_id !== item.account_id || position.instrument_id !== item.instrument_id)
    return false;
  if (item.preview) {
    if (
      !isExactSinglePreview(item.preview, monthId, {
        account_id: item.account_id,
        instrument_id: item.instrument_id,
        position_snapshot_id: item.position_snapshot_id,
        forecast_version: "",
      })
    )
      return false;
  }
  return true;
}

function isExactBatchPreview(
  value: PayoutBatchPreview,
  monthId: number,
  version: string,
  positions: PositionSnapshot[],
  requestedIds?: number[],
): boolean {
  if (value.reporting_month_id !== monthId || value.forecast_version !== version) return false;
  if (new Set(value.items.map((item) => item.position_snapshot_id)).size !== value.items.length)
    return false;
  return value.items.every((item) => isConsistentBatchItem(item, monthId, positions, requestedIds));
}

/**
 * Authoritative calendar proof for one applied payout. The canonical merged
 * calendar may represent a persisted payout either as a provider row or,
 * when reconciliation says count_manual (or counting is unresolved), as a
 * manual row carrying the applied identity in linked_provider_payout_id.
 * When the apply result claims an expected/manual reconciliation identity,
 * the same manual row must prove both the manual source_id and the link.
 */
function isAppliedPayoutRepresented(
  item: PayoutApplyResult["items"][number],
  calendar: PayoutCalendarMonth[],
  group: FrozenPayoutGroup,
  expected: ExpectedFlow[],
): boolean {
  const payload = group.payload;
  const reviewed = group.reviewedRows.find(
    (row) =>
      row.provider === item.provider &&
      row.instrument_uid === item.instrument_uid &&
      row.event_kind === item.event_kind &&
      row.identity_key === item.identity_key,
  );
  const counting = item.counting_decision ?? reviewed?.reconciliation?.counting_decision;
  const manualId = item.expected_cash_flow_id ?? reviewed?.reconciliation?.expected_cash_flow_id;
  const rows = calendar
    .flatMap((entry) => entry.items)
    .filter(
      (row) =>
        row.account_id === payload.account_id &&
        row.instrument_id === payload.instrument_id &&
        row.flow_type === item.event_kind,
    );
  const provider = rows.find(
    (row) =>
      row.source_kind === "provider" &&
      row.source_id === item.payout_id &&
      row.provider === item.provider &&
      row.provider_instrument_uid === item.instrument_uid &&
      row.provider_identity_key === item.identity_key &&
      row.provider_lifecycle === item.lifecycle &&
      row.expected_date === reviewed?.payment_date &&
      row.expected_net_amount.amount === item.total_amount.amount &&
      row.expected_net_amount.currency === item.total_amount.currency,
  );
  if (manualId == null)
    return (
      !!provider &&
      provider.reconciliation_id === null &&
      provider.counting_decision === null &&
      provider.linked_manual_id === null
    );
  const manual = expected.find(
    (row) =>
      row.id === manualId &&
      row.account_id === payload.account_id &&
      row.instrument_id === payload.instrument_id &&
      row.flow_type === item.event_kind,
  );
  if (!manual) return false;
  const manualProof = rows.some(
    (row) =>
      row.source_kind === "manual" &&
      row.source_id === manualId &&
      row.linked_provider_payout_id === item.payout_id &&
      row.reconciliation_id === item.reconciliation_id &&
      row.counting_decision === counting &&
      row.expected_date === manual.expected_date &&
      row.expected_net_amount.amount === manual.expected_net_amount.amount &&
      row.expected_net_amount.currency === manual.expected_net_amount.currency,
  );
  const providerProof =
    !!provider &&
    provider.reconciliation_id === item.reconciliation_id &&
    provider.counting_decision === counting &&
    provider.linked_manual_id === manualId;
  if (counting === "count_manual") return manualProof;
  if (counting === "count_provider") return providerProof;
  return counting === "keep_both" && providerProof && manualProof;
}

function payoutSubtotal(rows: PayoutPreview["rows"], principal: boolean): string {
  const relevant = rows.filter((row) => (row.event_kind === "redemption") === principal);
  const totals = new Map<string, bigint>();
  for (const row of relevant) {
    const value = row.total_amount;
    if (!value || !/^\d+\.\d{2}$/.test(value.amount)) return "не определён";
    const minor = BigInt(value.amount.replace(".", ""));
    totals.set(value.currency, (totals.get(value.currency) ?? 0n) + minor);
  }
  if (!relevant.length) return "нет событий этого типа";
  return [...totals]
    .map(
      ([currency, minor]) => `${minor / 100n}.${String(minor % 100n).padStart(2, "0")} ${currency}`,
    )
    .join("; ");
}

const PAYOUT_ATTENTION: Record<string, string> = {
  revised: "Изменена: проверь детали",
  possible_manual_duplicate: "Возможный ручной дубль: укажи способ учёта и ручную запись",
  cancelled_by_provider: "Отменена провайдером",
  missing_from_provider: "Отсутствует в ответе провайдера",
  tentative: "Предварительное событие",
  ambiguous_identity: "Не удалось однозначно определить событие",
  unsupported: "Не поддерживается",
  unavailable: "Недоступно",
  error: "Ошибка",
  position_gone: "Позиция отсутствует",
};

function PayoutForecastTool({
  period,
  writeActive,
  monthId,
  close,
  onApplyingChange,
  currentForecast,
}: {
  period: PayoutSelection;
  writeActive: boolean;
  currentForecast: boolean;
  onApplyingChange: (active: boolean) => void;
  monthId: number;
  close: MonthlyCloseReturnContext | null;
}) {
  const client = useQueryClient();
  const alive = useRef(true);
  const readHint = useId();
  const readDescription = (
    <p id={readHint} className={styles.readHint}>
      «Перечитать календарь» покажет сохранённый прогноз без запроса к Т-Инвест.
    </p>
  );
  const readGeneration = useRef(0);
  const applyGeneration = useRef(0);
  // B4: explicit context revision for the whole apply + readback lifetime.
  // Any position/version edit retires an in-flight completion.
  const contextRevision = useRef(0);

  const [month, setMonth] = useState<ReportingMonth | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [positions, setPositions] = useState<PositionSnapshot[]>([]);
  const [calendar, updateCalendar] = useState<PayoutCalendarMonth[]>([]);
  const [calendarRevision, setCalendarRevision] = useState(0);
  const setCalendar = useCallback((rows: PayoutCalendarMonth[]) => {
    setCalendarRevision((value) => value + 1);
    updateCalendar(rows);
  }, []);
  const [refreshStatus, setRefreshStatus] = useState<PayoutRefreshStatus | null>(null);
  const [mappings, setMappings] = useState<InstrumentMarketMapping[]>([]);
  const [mappingUnavailable, setMappingUnavailable] = useState(false);
  const [diagnosticsPending, setDiagnosticsPending] = useState(true);
  const [savedConflict, setSavedConflict] = useState<boolean | null>(null);
  const [calendarLoaded, setCalendarLoaded] = useState(false);
  const [calendarScope, setCalendarScope] = useState<{ version: string; fromDate?: string }>();
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [expectedCount, setExpectedCount] = useState<number | null>(null);

  const [selectedPositionId, setSelectedPositionId] = useState("");
  const location = useLocation();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const forecastVersion = params.get("payoutVersion") ?? "v1";

  const [preview, setPreview] = useState<PayoutPreview | null>(null);
  const [previewMeta, setPreviewMeta] = useState<{
    monthId: number;
    version: string;
    positionSnapshotId: number;
  } | null>(null);
  const [batchPreview, setBatchPreview] = useState<PayoutBatchPreview | null>(null);
  const [batchMeta, setBatchMeta] = useState<{ monthId: number; version: string } | null>(null);

  const [loadingContext, setLoadingContext] = useState(true);
  const [contextError, setContextError] = useState<string | null>(null);
  const [monthMismatch, setMonthMismatch] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [batchLoading, setBatchLoading] = useState(false);
  const [applying, setApplying] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [lastApplyResult, setLastApplyResult] = useState<PayoutApplyResult | null>(null);
  const [selectedGroups, setSelectedGroups] = useState<Record<number, PayoutApplySelection[]>>({});
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [selectionCommands, setSelectionCommands] = useState<
    Record<number, { revision: number; action: "eligible" | "clear" }>
  >({});
  const [pendingBulk, setPendingBulk] = useState<FrozenPayoutGroup[] | null>(null);
  const [executionResults, setExecutionResults] = useState<PayoutExecutionResult[]>([]);
  const [activeGroup, setActiveGroup] = useState<number | null>(null);
  const stopRequested = useRef(false);
  const [retiredPreview, setRetiredPreview] = useState(false);
  const [pendingApply, setPendingApply] = useState<PendingApply | null>(null);

  const readOnly = month?.status === "closed";
  const version = period.version;
  const fromDate = !period.report ? period.from : undefined;
  const calendarReady =
    calendarLoaded && calendarScope?.version === version && calendarScope.fromDate === fromDate;

  const accountById = useMemo(
    () => new Map(accounts.map((account) => [account.id, account])),
    [accounts],
  );
  const instrumentById = useMemo(
    () => new Map(instruments.map((instrument) => [instrument.id, instrument])),
    [instruments],
  );
  const selectedPosition = useMemo(
    () => positions.find((position) => String(position.id) === selectedPositionId) ?? null,
    [positions, selectedPositionId],
  );
  const positionLabel = useMemo(() => {
    if (!selectedPosition) return null;
    const account = accountById.get(selectedPosition.account_id);
    const instrument = instrumentById.get(selectedPosition.instrument_id);
    const instrumentText = instrument
      ? `${instrument.short_name === undefined ? instrument.name : (instrument.short_name ?? "Без названия")}${instrument.ticker ? ` (${instrument.ticker})` : ""}`
      : "Неизвестный инструмент";
    return `${account?.name ?? "Неизвестный счёт"} · ${instrumentText}`;
  }, [accountById, instrumentById, selectedPosition]);

  function positionLabelFor(accountId: number, instrumentId: number): string {
    const account = accountById.get(accountId);
    const instrument = instrumentById.get(instrumentId);
    const instrumentText = instrument
      ? `${instrument.short_name === undefined ? instrument.name : (instrument.short_name ?? "Без названия")}${instrument.ticker ? ` (${instrument.ticker})` : ""}`
      : "Неизвестный инструмент";
    return `${instrumentText} · ${account?.name ?? "Неизвестный счёт"}`;
  }

  const readContext = useCallback(
    async (target: number, targetVersion: string) => {
      const generation = ++readGeneration.current;
      setLoadingContext(true);
      setContextError(null);
      setMonthMismatch(false);
      setMappings([]);
      setMappingUnavailable(false);
      setSavedConflict(null);
      setDiagnosticsPending(true);
      try {
        // The status supplies the date and caveats, not the calendar amounts.
        const statusRead = getPayoutRefreshStatus(target).catch(() => null);
        const [freshMonth, accountRows, instrumentRows, allPositions, calendarRead, expectedRows] =
          await Promise.all([
            getMonth(target),
            // The neighbouring statement form observes these same catalogues.
            // Share in-flight GETs but still reread on an explicit refresh.
            client.fetchQuery({
              queryKey: queryKeys.accounts,
              queryFn: ({ signal }) => listAccounts(signal),
              staleTime: 0,
            }),
            client.fetchQuery({
              queryKey: queryKeys.activeInstruments,
              queryFn: ({ signal }) => listInstruments({ active: true }, signal),
              staleTime: 0,
            }),
            listPositions(target),
            listPayoutCalendar(
              target,
              targetVersion,
              undefined,
              currentForecast,
              fromDate,
              "deferred",
            ).catch(() => null),
            listExpectedFlows(target, targetVersion),
          ]);
        if (!alive.current || generation !== readGeneration.current) return;
        if (
          freshMonth.id !== target ||
          allPositions.some((row) => row.reporting_month_id !== target) ||
          expectedRows.some((row) => row.reporting_month_id !== target)
        ) {
          setMonthMismatch(true);
          setMonth(null);
          setAccounts([]);
          setInstruments([]);
          setPositions([]);
          setCalendar([]);
          setCalendarLoaded(false);
          setRefreshStatus(null);
          setExpectedCount(null);
          return;
        }
        setMonth(freshMonth);
        setAccounts(accountRows);
        setInstruments(instrumentRows);
        if (calendarRead) {
          setCalendar(calendarRead);
          setCalendarScope({ version: targetVersion, fromDate });
          setCalendarLoaded(true);
          setRefreshStatus(null);
        }
        const refreshRead = await statusRead;
        if (!alive.current || generation !== readGeneration.current) return;
        const excluded = new Set(
          (refreshRead?.reporting_month_id === target
            ? refreshRead.excluded_account_ids
            : undefined) ??
            accountRows
              .filter(
                (account) =>
                  account.include_in_capital === false && account.include_in_returns === false,
              )
              .map((account) => account.id),
        );
        const positionRows = allPositions.filter((row) => !excluded.has(row.account_id));
        setPositions(positionRows);
        setExpectedCount(expectedRows.filter((row) => !excluded.has(row.account_id)).length);
        // Date and status must describe the same successful calendar read.
        if (calendarRead && refreshRead?.reporting_month_id === target)
          setRefreshStatus(refreshRead);
        if (!calendarRead || refreshRead?.reporting_month_id !== target) {
          setContextError("Не удалось перечитать сохранённый прогноз или его состояние.");
        }
        setSelectedPositionId((current) =>
          positionRows.some((row) => String(row.id) === current)
            ? current
            : positionRows[0]
              ? String(positionRows[0].id)
              : "",
        );
        setLoadingContext(false);
        const mappingInstrumentIds = [
          ...new Set(
            positionRows
              .filter((position) => {
                const instrument = instrumentRows.find((row) => row.id === position.instrument_id);
                return (
                  instrument &&
                  ["stock", "bond"].includes(instrument.instrument_type) &&
                  /^\d+(?:\.\d+)?$/.test(position.quantity) &&
                  /[1-9]/.test(position.quantity)
                );
              })
              .map((row) => row.instrument_id),
          ),
        ];
        const mappingReadsPromise = Promise.allSettled(
          mappingInstrumentIds.map(async (id) => {
            const value = await getInstrumentMapping(id);
            if (value.instrument_id !== id) throw new Error("Сопоставление другой бумаги.");
            return value;
          }),
        );
        const [mappingReads, readiness] = await Promise.all([
          mappingReadsPromise,
          getCloseReadiness(target).catch(() => null),
        ]);
        if (!alive.current || generation !== readGeneration.current) return;
        setMappings(mappingReads.flatMap((row) => (row.status === "fulfilled" ? [row.value] : [])));
        setMappingUnavailable(mappingReads.some((row) => row.status === "rejected"));
        // Local-only readback: no provider request happens here.
        const readinessMatches =
          readiness &&
          readiness.year === freshMonth.year &&
          readiness.month === freshMonth.month &&
          readiness.status === freshMonth.status &&
          readiness.snapshot_date === freshMonth.snapshot_date;
        setSavedConflict(
          readinessMatches
            ? readiness.items.some((item) => item.code === "unresolved_payout_reconciliation")
            : null,
        );
        setDiagnosticsPending(false);
      } catch (cause) {
        if (alive.current && generation === readGeneration.current)
          setContextError(formatApiError(cause));
      } finally {
        if (alive.current && generation === readGeneration.current) setLoadingContext(false);
      }
    },
    [client, currentForecast, setCalendar, fromDate],
  );

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      readGeneration.current += 1;
      applyGeneration.current += 1;
    };
  }, []);

  const versionRef = useRef(version);
  useEffect(() => {
    // Version is an explicit preview identity: local calendar reloads,
    // any previous provider preview becomes stale and can no longer apply.
    // Explicit local context only. Provider preview stays behind buttons.
    if (versionRef.current !== version) {
      versionRef.current = version;
      contextRevision.current += 1;
      setPreview(null);
      setPreviewMeta(null);
      setBatchPreview(null);
      setBatchMeta(null);
      setActionError(null);
      setLastApplyResult(null);
      setPendingBulk(null);
      setPendingApply(null);
      setCalendar([]);
      setCalendarLoaded(false);
      setRefreshStatus(null);
    }
    void readContext(monthId, version);
  }, [monthId, version, readContext, setCalendar]);

  function handleVersionChange(next: string) {
    const query = new URLSearchParams(params);
    query.set("payoutVersion", next);
    query.set("payoutStart", period.report ? "report" : "today");
    navigate(
      { search: query.toString(), hash: location.hash },
      { replace: true, preventScrollReset: true },
    );
  }

  function contextPayload(): PayoutContextRequest | null {
    if (!selectedPosition || !version) return null;
    return {
      account_id: selectedPosition.account_id,
      instrument_id: selectedPosition.instrument_id,
      position_snapshot_id: selectedPosition.id,
      forecast_version: version,
    };
  }

  async function handlePreview() {
    const payload = contextPayload();
    if (!payload || applying || previewLoading || batchLoading || isPayoutExecutionActive()) return;
    const token = ++applyGeneration.current;
    setPreviewLoading(true);
    setActionError(null);
    setLastApplyResult(null);
    try {
      const value = await previewPayouts(monthId, payload);
      if (!alive.current || token !== applyGeneration.current) return;
      if (!isExactSinglePreview(value, monthId, payload)) {
        setPreview(null);
        setPreviewMeta(null);
        setActionError(IDENTITY_MISMATCH_MESSAGE);
        return;
      }
      await readContext(monthId, version);
      if (!alive.current || token !== applyGeneration.current) return;
      setRetiredPreview(false);
      setPreview(value);
      setPreviewMeta({
        monthId,
        version,
        positionSnapshotId: payload.position_snapshot_id,
      });
    } catch (cause) {
      if (!alive.current || token !== applyGeneration.current) return;
      setPreview(null);
      setPreviewMeta(null);
      setActionError(formatApiError(cause));
    } finally {
      if (alive.current && token === applyGeneration.current) setPreviewLoading(false);
    }
  }

  async function handleBatchPreview(positionSnapshotIds?: number[]) {
    if (!version || applying || previewLoading || batchLoading || isPayoutExecutionActive()) return;
    const token = ++applyGeneration.current;
    // Capture the current position identities for exact batch validation.
    const positionsAtRequest = positions;
    setBatchLoading(true);
    setActionError(null);
    setLastApplyResult(null);
    try {
      const value = await previewPayoutsBatch(monthId, version, positionSnapshotIds);
      if (!alive.current || token !== applyGeneration.current) return;
      if (!isExactBatchPreview(value, monthId, version, positionsAtRequest, positionSnapshotIds)) {
        setBatchPreview(null);
        setBatchMeta(null);
        setActionError(IDENTITY_MISMATCH_MESSAGE);
        return;
      }
      await readContext(monthId, version);
      if (!alive.current || token !== applyGeneration.current) return;
      setRetiredPreview(false);
      setSelectedGroups({});
      setExpanded(new Set());
      setSelectionCommands({});
      setBatchPreview(value);
      setBatchMeta({ monthId, version });
    } catch (cause) {
      if (!alive.current || token !== applyGeneration.current) return;
      setBatchPreview(null);
      setBatchMeta(null);
      setActionError(formatApiError(cause));
    } finally {
      if (alive.current && token === applyGeneration.current) setBatchLoading(false);
    }
  }

  async function handleBatchPositionRefresh(positionSnapshotId: number) {
    const position = positions.find((row) => row.id === positionSnapshotId);
    if (!position || applying || previewLoading || batchLoading || isPayoutExecutionActive())
      return;
    const requested: PayoutContextRequest = {
      account_id: position.account_id,
      instrument_id: position.instrument_id,
      position_snapshot_id: position.id,
      forecast_version: version,
    };
    const token = ++applyGeneration.current;
    setPreviewLoading(true);
    setActionError(null);
    setLastApplyResult(null);
    try {
      const value = await previewPayouts(monthId, requested);
      if (!alive.current || token !== applyGeneration.current) return;
      // A refreshed item must prove its own identity and can only replace
      // the batch item with the same PositionSnapshot id.
      if (!isExactSinglePreview(value, monthId, requested)) {
        setActionError(IDENTITY_MISMATCH_MESSAGE);
        return;
      }
      await readContext(monthId, version);
      if (!alive.current || token !== applyGeneration.current) return;
      setRetiredPreview(false);
      setBatchPreview((current) =>
        current
          ? {
              ...current,
              items: current.items.map((item) =>
                item.position_snapshot_id === positionSnapshotId &&
                item.account_id === requested.account_id &&
                item.instrument_id === requested.instrument_id
                  ? {
                      ...item,
                      status: value.rows.length === 0 ? "no_events" : "previewed",
                      message: null,
                      preview: value,
                    }
                  : item,
              ),
            }
          : current,
      );
    } catch (cause) {
      if (!alive.current || token !== applyGeneration.current) return;
      setActionError(formatApiError(cause));
    } finally {
      if (alive.current && token === applyGeneration.current) setPreviewLoading(false);
    }
  }

  function requestSingleApply(rows: PayoutApplySelection[]) {
    const payload = contextPayload();
    if (
      !payload ||
      rows.length === 0 ||
      applying ||
      previewLoading ||
      batchLoading ||
      retiredPreview ||
      isPayoutExecutionActive()
    )
      return;
    if (readOnly) {
      setActionError(reasonCopy("closed_month", { surface: "payoutApply" }).message);
      return;
    }
    if (
      !preview ||
      !previewMeta ||
      previewMeta.monthId !== monthId ||
      previewMeta.version !== version ||
      previewMeta.positionSnapshotId !== payload.position_snapshot_id ||
      !isExactSinglePreview(preview, monthId, payload)
    ) {
      setPreview(null);
      setPreviewMeta(null);
      setActionError(STALE_APPLY_MESSAGE);
      return;
    }
    setPendingApply({
      payload,
      rows,
      previewMonthId: monthId,
      previewVersion: version,
      batchPreviewId: null,
    });
  }

  function requestBatchApply(previewValue: PayoutPreview, rows: PayoutApplySelection[]) {
    if (
      previewValue.position_snapshot_id === null ||
      applying ||
      previewLoading ||
      batchLoading ||
      retiredPreview ||
      isPayoutExecutionActive()
    )
      return;
    if (readOnly) {
      setActionError(reasonCopy("closed_month", { surface: "payoutApply" }).message);
      return;
    }
    if (
      !batchMeta ||
      batchMeta.monthId !== monthId ||
      batchMeta.version !== version ||
      previewValue.reporting_month_id !== monthId
    ) {
      setBatchPreview(null);
      setBatchMeta(null);
      setActionError(STALE_APPLY_MESSAGE);
      return;
    }
    setPendingApply({
      payload: {
        account_id: previewValue.account_id,
        instrument_id: previewValue.instrument_id,
        position_snapshot_id: previewValue.position_snapshot_id,
        forecast_version: version,
      },
      rows,
      previewMonthId: monthId,
      previewVersion: version,
      batchPreviewId: previewValue.position_snapshot_id,
    });
  }

  function selectionCommand(ids: number[], action: "eligible" | "clear") {
    setSelectionCommands((current) => {
      const next = { ...current };
      for (const id of ids) next[id] = { revision: (current[id]?.revision ?? 0) + 1, action };
      return next;
    });
  }

  function requestBulkApply() {
    if (
      applying ||
      previewLoading ||
      batchLoading ||
      retiredPreview ||
      readOnly ||
      isPayoutExecutionActive() ||
      !batchPreview ||
      batchMeta?.monthId !== monthId ||
      batchMeta.version !== version
    )
      return;
    const groups = batchPreview.items.flatMap((item) => {
      const rows = selectedGroups[item.position_snapshot_id] ?? [];
      if (!item.preview || !rows.length) return [];
      return [
        {
          payload: {
            account_id: item.account_id,
            instrument_id: item.instrument_id,
            position_snapshot_id: item.position_snapshot_id,
            forecast_version: version,
          },
          rows,
          quantity: item.preview.quantity,
          label: positionLabelFor(item.account_id, item.instrument_id),
          reviewedRows: item.preview.rows,
        },
      ];
    });
    if (groups.length) setPendingBulk(structuredClone(groups));
  }

  async function runSelection(groups: FrozenPayoutGroup[], single: boolean) {
    if (
      applying ||
      previewLoading ||
      batchLoading ||
      isPayoutExecutionActive() ||
      retiredPreview ||
      readOnly
    )
      return;
    // Fence any preview activation queued before the busy state was painted.
    // Its late response must never rearm a consumed/UNKNOWN selection.
    applyGeneration.current += 1;
    setPreviewLoading(false);
    setBatchLoading(false);
    const frozenRevision = contextRevision.current;
    const frozenMonthId = monthId;
    const frozenVersion = version;
    const current = () =>
      alive.current &&
      contextRevision.current === frozenRevision &&
      versionRef.current === frozenVersion;
    stopRequested.current = false;
    setApplying(true);
    onApplyingChange(true);
    setRetiredPreview(true);
    setPendingApply(null);
    setPendingBulk(null);
    setActionError(null);
    setLastApplyResult(null);
    try {
      const results = await executePayoutSelection(groups, {
        current,
        stop: () => stopRequested.current,
        progress: (results, active) => {
          if (!alive.current) return;
          setExecutionResults(results);
          setActiveGroup(active);
        },
        before: async (group) => {
          const [freshMonth, allPositions] = await Promise.all([
            getMonth(frozenMonthId),
            listPositions(frozenMonthId),
          ]);
          const freshPositions = allPositions.filter(
            (row) => !refreshStatus?.excluded_account_ids?.includes(row.account_id),
          );
          const position = freshPositions.find(
            (row) => row.id === group.payload.position_snapshot_id,
          );
          return (
            freshMonth.id === frozenMonthId &&
            freshMonth.status !== "closed" &&
            freshMonth.year === month?.year &&
            freshMonth.month === month?.month &&
            freshMonth.snapshot_date === month?.snapshot_date &&
            freshPositions.length === positions.length &&
            positions.every((old) =>
              freshPositions.some(
                (value) =>
                  value.id === old.id &&
                  value.reporting_month_id === old.reporting_month_id &&
                  value.account_id === old.account_id &&
                  value.instrument_id === old.instrument_id &&
                  value.quantity === old.quantity,
              ),
            ) &&
            !!position &&
            position.reporting_month_id === frozenMonthId &&
            position.account_id === group.payload.account_id &&
            position.instrument_id === group.payload.instrument_id &&
            position.quantity === group.quantity
          );
        },
        apply: (group) => applyPayouts(frozenMonthId, { ...group.payload, rows: group.rows }),
        verify: async (group, result) => {
          const [rereadMonth, rereadCalendar, rereadRefresh, rereadExpected, readiness] =
            await Promise.all([
              getMonth(frozenMonthId),
              listPayoutCalendar(frozenMonthId, frozenVersion),
              getPayoutRefreshStatus(frozenMonthId),
              listExpectedFlows(frozenMonthId, frozenVersion),
              getCloseReadiness(frozenMonthId),
            ]);
          if (
            !current() ||
            rereadMonth.id !== frozenMonthId ||
            rereadMonth.status === "closed" ||
            rereadMonth.year !== month?.year ||
            rereadMonth.month !== month?.month ||
            rereadMonth.snapshot_date !== month?.snapshot_date ||
            rereadRefresh.reporting_month_id !== frozenMonthId ||
            rereadExpected.some(
              (row) =>
                row.reporting_month_id !== frozenMonthId || row.forecast_version !== frozenVersion,
            ) ||
            readiness.year !== rereadMonth.year ||
            readiness.month !== rereadMonth.month ||
            readiness.snapshot_date !== rereadMonth.snapshot_date ||
            readiness.status !== rereadMonth.status ||
            !result.items.every((item) =>
              isAppliedPayoutRepresented(item, rereadCalendar, group, rereadExpected),
            )
          )
            return false;
          setMonth(rereadMonth);
          setSavedConflict(
            readiness.items.some((item) => item.code === "unresolved_payout_reconciliation"),
          );
          if (fromDate) {
            setCalendarLoaded(false);
            void readContext(monthId, version);
          } else setCalendar(rereadCalendar);
          setRefreshStatus(rereadRefresh);
          setExpectedCount(rereadExpected.length);
          await client.invalidateQueries({ refetchType: "none" });
          if (!current()) return false;
          if (single) setLastApplyResult(result);
          return true;
        },
      });
      if (!current() || results === null) return;
      // Every submitted attempt consumes this preview, including a lost reply.
      // Another mutation requires a fresh explicit preview and confirmation.
      setRetiredPreview(true);
      setSelectedGroups({});
      const unresolved = results.find((row) => row.outcome !== "CONFIRMED");
      if (unresolved)
        setActionError(
          unresolved.outcome === "APPLIED_UNVERIFIED"
            ? UNCONFIRMED_READBACK_MESSAGE
            : unresolved.outcome === "STALE_NO_WRITE"
              ? reasonCopy("preview_changed", { surface: "payoutApply" }).message
              : unresolved.message,
        );
      setPreview(null);
      setPreviewMeta(null);
      setBatchPreview(null);
      setBatchMeta(null);
    } finally {
      onApplyingChange(false);
      if (alive.current) {
        setApplying(false);
        setActiveGroup(null);
      }
    }
  }

  async function confirmPendingApply() {
    const pending = pendingApply;
    if (!pending || pending.previewMonthId !== monthId || pending.previewVersion !== version)
      return;
    if (
      pending.batchPreviewId === null &&
      contextPayload()?.position_snapshot_id !== pending.payload.position_snapshot_id
    )
      return;
    const value =
      pending.batchPreviewId === null
        ? preview
        : batchPreview?.items.find((row) => row.position_snapshot_id === pending.batchPreviewId)
            ?.preview;
    if (!value) return;
    await runSelection(
      [
        {
          payload: { ...pending.payload },
          rows: structuredClone(pending.rows),
          quantity: value.quantity,
          label: positionLabelFor(pending.payload.account_id, pending.payload.instrument_id),
          reviewedRows: value.rows,
        },
      ],
      true,
    );
  }

  const manualEditorHref = month
    ? close
      ? withMonthlyCloseReturn(
          `/v2/data/months/${month.id}?section=payouts`,
          close.monthId,
          close.step,
          close.origin,
        )
      : `/v2/data/months/${month.id}?section=payouts`
    : null;

  function reloadCalendar() {
    contextRevision.current += 1;
    setPendingApply(null);
    setPendingBulk(null);
    setPreview(null);
    setPreviewMeta(null);
    setBatchPreview(null);
    setBatchMeta(null);
    setSelectedGroups({});
    void readContext(monthId, version);
  }

  // Geometry only. Labels retain the authoritative calendar money.
  const automatic = version === "v1" ? refreshStatus?.automatic_refresh : undefined;
  const forecastDate = version === "v1" ? refreshStatus?.forecast_as_of : undefined;
  const dateLabel = forecastDate
    ? `Последний прогноз: ${formatDate(forecastDate)}.`
    : loadingContext
      ? "Уточняем дату прогноза…"
      : "Дата последнего прогноза неизвестна.";
  const attention: string[] = [];
  if (contextError || automatic?.status === "error") {
    attention.push(
      `Обновление недоступно. ${calendarReady ? "Показан прежний прогноз." : "Сохранённый прогноз не загружен."} ${dateLabel}`,
    );
  } else if (automatic?.status === "pending" || automatic?.status === "running") {
    attention.push("Прогноз обновляется. Пока показаны сохранённые выплаты.");
  } else if (automatic?.status === "partial" || automatic?.status === "needs_review") {
    attention.push("Прогноз неполный: часть бумаг требует проверки.");
  }
  if (automatic?.reason_codes.includes("draft_changed")) {
    attention.push("Данные месяца изменились. Прежний прогноз может быть устаревшим.");
  }
  if (
    automatic?.reason_codes.some((code) =>
      [
        "possible_manual_duplicate",
        "ambiguous_identity",
        "saved_provider_identity_changed",
      ].includes(code),
    )
  ) {
    attention.push("Есть конфликт выплат или сопоставления бумаг. Проверь подробности.");
  }
  if (refreshStatus?.positions_changed) {
    attention.push(
      `Изменились позиции: ${refreshStatus.positions_changed}. Сохранённый прогноз требует проверки.`,
    );
  }
  if (savedConflict)
    attention.push("Есть несогласованные выплаты. Проверь способ учёта в подробностях.");
  if (!diagnosticsPending && savedConflict === null)
    attention.push("Не удалось проверить согласованность выплат.");
  if (mappingUnavailable) attention.push("Не удалось проверить сопоставление части бумаг.");
  if (positions.some((position) => !instrumentById.has(position.instrument_id))) {
    attention.push("Часть бумаг не найдена в справочнике. Прогноз может быть неполным.");
  }
  for (const mapping of mappings) {
    if (mapping.state === "mapped" && mapping.identity?.provider === "t_invest") continue;
    const instrument = instrumentById.get(mapping.instrument_id);
    const name =
      instrument?.short_name === undefined
        ? (instrument?.name ?? "Без названия")
        : (instrument.short_name ?? "Без названия");
    const problem =
      mapping.state === "unmapped"
        ? "нет сопоставления с T-Invest"
        : mapping.state === "excluded"
          ? "исключена из прогноза"
          : "требуется сопоставление с T-Invest";
    attention.push(`${name}: ${problem}.`);
  }
  if (
    period.range === 12 &&
    calendarReady &&
    calendar.some((entry) => entry.actual_attribution_coverage === "unknown")
  ) {
    attention.push("Полнота выплат неизвестна. В итогах показана известная часть.");
  }
  const reviewedPreviews = [
    ...(preview ? [preview] : []),
    ...(batchPreview?.items.flatMap((item) => (item.preview ? [item.preview] : [])) ?? []),
  ];
  for (const value of reviewedPreviews) {
    if (
      value.rows.some((row) =>
        ["possible_manual_duplicate", "ambiguous_identity", "revised"].includes(row.status),
      )
    ) {
      attention.push(
        `${positionLabelFor(value.account_id, value.instrument_id)}: есть конфликт или изменение выплаты. Проверь подробности.`,
      );
    }
  }
  if (batchPreview?.items.some((item) => ["error", "skipped"].includes(item.status))) {
    attention.push("Для части бумаг прогноз недоступен. Проверь подробности.");
  }
  if (actionError) attention.push("Операция не завершена. Проверь подробности.");

  if (loadingContext && !month && !contextError && !monthMismatch) {
    return <LoadingState description="Загружаем локальный календарь…" inline />;
  }
  if (contextError && !month) {
    return (
      <section className={styles.overview} aria-label="Основной прогноз">
        <h2>Прогноз недоступен</h2>
        <p>Не удалось загрузить сохранённые выплаты. Дата последнего прогноза неизвестна.</p>
        {readDescription}
        <div className="toolbar">
          <Button
            type="button"
            disabled={loadingContext}
            onClick={reloadCalendar}
            aria-describedby={readHint}
          >
            Перечитать календарь
          </Button>
          <Button
            type="button"
            aria-expanded={detailsOpen}
            aria-controls="payout-forecast-error"
            onClick={() => setDetailsOpen((value) => !value)}
          >
            Подробности
          </Button>
        </div>
        <div id="payout-forecast-error" hidden={!detailsOpen}>
          {contextError}
        </div>
      </section>
    );
  }
  if (monthMismatch) {
    return (
      <div className="inline-alert inline-alert--error" role="alert">
        Получен результат другого месяца. Обнови данные.
        <Button type="button" disabled={loadingContext} onClick={reloadCalendar}>
          Перечитать календарь
        </Button>
      </div>
    );
  }
  if (!month) return null;

  return (
    <div className={styles.tool}>
      <section aria-label="Основной прогноз" className={styles.overview}>
        <div className={styles.heading}>
          <div>
            <h2>
              {period.range !== 12 ? `Прогноз на ${period.range} дней` : "Прогноз на 12 месяцев"}
            </h2>
          </div>
          <div className="toolbar">
            <Button
              disabled={applying || loadingContext || previewLoading || batchLoading}
              onClick={reloadCalendar}
              type="button"
              aria-describedby={readHint}
            >
              {loadingContext ? "Читаем календарь…" : "Перечитать календарь"}
            </Button>
            <Button
              type="button"
              aria-expanded={detailsOpen}
              aria-controls="payout-forecast-details"
              onClick={() => setDetailsOpen((value) => !value)}
            >
              Подробности
            </Button>
          </div>
        </div>
        <p className="muted tiny">
          Приблизительно ·{" "}
          {version !== "v1" ? `Сохранённая версия «${version}».` : currentForecast ? "" : dateLabel}{" "}
          В суммах Т-Инвест личный налог не вычтен.
        </p>
        <PayoutPeriodControls selection={period} disabled={applying || writeActive} />
        {attention.length ? (
          <section className={styles.attention} aria-label="Требует внимания" role="status">
            <h3>Требует внимания</h3>
            <ul>
              {[...new Set(attention)].map((message) => (
                <li key={message}>{message}</li>
              ))}
            </ul>
          </section>
        ) : null}
        {calendarReady ? (
          <PayoutCalendar
            selection={period}
            calendar={calendar}
            instrumentById={instrumentById}
            month={month}
            revision={calendarRevision}
            current={currentForecast && version === "v1"}
            version={version}
          />
        ) : loadingContext ? (
          <UiV2Loading label="Загружаем локальный календарь…" />
        ) : (
          <p>Сохранённые выплаты пока недоступны.</p>
        )}
        {(currentForecast || !readOnly) && !close && version === "v1" && (
          <MonthDraftPayouts
            monthId={month.id}
            closed={readOnly}
            current={currentForecast}
            disabled={applying || loadingContext}
            onBusyChange={onApplyingChange}
            onCalendarRead={(rows, freshStatus) => {
              if (fromDate) {
                setCalendarLoaded(false);
                void readContext(monthId, version);
                return;
              }
              setCalendar(rows);
              setCalendarScope({ version, fromDate });
              setCalendarLoaded(true);
              if (freshStatus?.reporting_month_id === month.id) setRefreshStatus(freshStatus);
            }}
          />
        )}
      </section>
      <div id="payout-forecast-details" hidden={!detailsOpen} className={styles.diagnostics}>
        <h2>Подробности прогноза</h2>
        {readDescription}
        <p className={styles.composition}>
          За 12 месяцев · купоны{" "}
          {calendarReady && calendar.some((row) => row.items.length)
            ? calendarTotal(calendar.map((entry) => entry.coupon))
            : "Не определён"}
          {" / "}дивиденды{" "}
          {calendarReady && calendar.some((row) => row.items.length)
            ? calendarTotal(calendar.map((entry) => entry.dividend))
            : "Не определён"}
        </p>
        <p>Личный налог по выплатам T-Invest не учтён.</p>
        <p>
          Проверка в Т-Инвестициях получает предпросмотр; применение выбранных событий требует
          подтверждения.
        </p>
        <p>
          <Link to={`/v2/close?month=${monthId}&panel=brokers`}>
            Загрузка файлов месяца · PDF выплат
          </Link>
        </p>
        {automatic ? (
          <p>
            Автообновление: {automatic.status}
            {automatic.reason_codes.length ? ` · ${automatic.reason_codes.join(", ")}` : ""}
          </p>
        ) : null}
        {contextError ? (
          <div className="inline-alert inline-alert--error" role="alert">
            {contextError}
          </div>
        ) : null}
        <TInvestPayoutApplySummary result={lastApplyResult} />
        <Panel label="Операции" title="Проверка и применение прогноза">
          <div className="toolbar">
            <Button
              disabled={
                previewLoading ||
                batchLoading ||
                applying ||
                loadingContext ||
                positions.length === 0
              }
              onClick={() => void handleBatchPreview()}
              variant="primary"
              type="button"
            >
              {batchLoading ? "Запрашиваем…" : "Проверить в Т-Инвестициях"}
            </Button>
            <Button
              disabled={
                applying ||
                previewLoading ||
                batchLoading ||
                retiredPreview ||
                readOnly ||
                !Object.values(selectedGroups).some((rows) => rows.length)
              }
              onClick={requestBulkApply}
              type="button"
              variant="primary"
            >
              Применить выбранные
            </Button>
            <span role="status">
              Выбрано событий:{" "}
              {Object.values(selectedGroups).reduce((count, rows) => count + rows.length, 0)}
            </span>
            <Button
              disabled={applying || retiredPreview || readOnly || !batchPreview}
              onClick={() =>
                selectionCommand(
                  batchPreview?.items.map((item) => item.position_snapshot_id) ?? [],
                  "eligible",
                )
              }
              type="button"
            >
              Выбрать доступные
            </Button>
            <Button
              disabled={applying || !batchPreview}
              onClick={() =>
                selectionCommand(
                  batchPreview?.items.map((item) => item.position_snapshot_id) ?? [],
                  "clear",
                )
              }
              type="button"
            >
              Очистить выбор
            </Button>
            <Button
              disabled={!batchPreview}
              onClick={() =>
                setExpanded(new Set(batchPreview?.items.map((item) => item.position_snapshot_id)))
              }
              type="button"
            >
              Развернуть всё
            </Button>
            <Button disabled={!batchPreview} onClick={() => setExpanded(new Set())} type="button">
              Свернуть всё
            </Button>
            {applying ? (
              <Button
                type="button"
                onClick={() => {
                  stopRequested.current = true;
                }}
              >
                Остановить после текущей группы
              </Button>
            ) : null}
          </div>
          {actionError ? (
            <div role="alert" className="inline-alert inline-alert--warn">
              {actionError}
            </div>
          ) : null}
          {executionResults.length ? (
            <div aria-live="polite">
              <p>
                Результат по группам. Подтверждено:{" "}
                {executionResults.filter((row) => row.outcome === "CONFIRMED").length} из{" "}
                {executionResults.length}.
              </p>
              {executionResults.map((row, index) => (
                <p key={row.group.payload.position_snapshot_id}>
                  <strong>{row.group.label}</strong>: {PAYOUT_OUTCOME_LABELS[row.outcome]} · версия
                  «{row.group.payload.forecast_version}» ·{" "}
                  {activeGroup === index
                    ? "Проверяем / применяем…"
                    : row.message.replaceAll("об Apply", "о применении")}
                </p>
              ))}
            </div>
          ) : null}
        </Panel>

        {refreshStatus && refreshStatus.positions_changed > 0 ? (
          <div className="inline-alert inline-alert--warn payout-refresh-needed" role="status">
            <div>
              <strong>Прогноз выплат требует обновления.</strong> {refreshStatus.positions_changed}{" "}
              позиции изменились локально; T-Invest ещё не перечитан.
            </div>
            <Button
              disabled={batchLoading || applying || loadingContext}
              onClick={() =>
                void handleBatchPreview(
                  refreshStatus.items.map((item) => item.position_snapshot_id),
                )
              }
              type="button"
            >
              {batchLoading ? "Запрашиваем…" : "Проверить изменённые"}
            </Button>
          </div>
        ) : null}

        <Panel label="Синхронизация" title="Проверка позиций T-Invest">
          {batchPreview ? (
            <div className="stack-18 payout-batch-results">
              <TInvestBatchSummary preview={batchPreview} />
              {batchPreview.items.map((item) => {
                const itemLabel = positionLabelFor(item.account_id, item.instrument_id);
                const previewValue = item.preview;
                const attention = previewValue?.rows.filter(
                  (row) => row.status !== "new" && row.status !== "unchanged",
                );
                return (
                  <div className="payout-batch-results__group" key={item.position_snapshot_id}>
                    <div className="payout-batch-results__heading">
                      <strong>{itemLabel}</strong>
                      <TInvestBatchItemStatus item={item} />
                    </div>
                    <p>
                      Событий: {previewValue?.rows.length ?? 0} · Выбрано:{" "}
                      {selectedGroups[item.position_snapshot_id]?.length ?? 0}
                    </p>
                    <p>
                      Доход: {payoutSubtotal(previewValue?.rows ?? [], false)} · Возврат капитала:{" "}
                      {payoutSubtotal(previewValue?.rows ?? [], true)}
                    </p>
                    {attention?.length ? (
                      <p>
                        {attention
                          .map(
                            (row) =>
                              `${PAYOUT_ATTENTION[row.status] ?? "Требует проверки"}${row.message ? `: ${row.message}` : ""}`,
                          )
                          .join(" · ")}
                      </p>
                    ) : null}
                    {previewValue?.rows.some((row) => row.status === "unchanged") ? (
                      <p>Уже сохранено; повторно не отправляется.</p>
                    ) : null}
                    {item.message ? <p role="status">{item.message}</p> : null}
                    <Button
                      type="button"
                      aria-expanded={expanded.has(item.position_snapshot_id)}
                      aria-controls={`payout-group-${item.position_snapshot_id}`}
                      onClick={() =>
                        setExpanded((current) => {
                          const next = new Set(current);
                          if (next.has(item.position_snapshot_id))
                            next.delete(item.position_snapshot_id);
                          else next.add(item.position_snapshot_id);
                          return next;
                        })
                      }
                    >
                      {expanded.has(item.position_snapshot_id) ? "Свернуть" : "Развернуть"}{" "}
                      {itemLabel}
                    </Button>
                    <Button
                      type="button"
                      disabled={applying || retiredPreview || readOnly || !previewValue}
                      onClick={() =>
                        selectionCommand(
                          [item.position_snapshot_id],
                          selectedGroups[item.position_snapshot_id]?.length ? "clear" : "eligible",
                        )
                      }
                    >
                      Выбрать / очистить {itemLabel}
                    </Button>
                    <div
                      id={`payout-group-${item.position_snapshot_id}`}
                      hidden={!expanded.has(item.position_snapshot_id)}
                    >
                      {previewValue ? (
                        <PayoutPreviewPanel
                          applying={applying}
                          error={null}
                          forecastVersion={version}
                          loading={previewLoading || batchLoading}
                          onApply={(rows) => requestBatchApply(previewValue, rows)}
                          onForecastVersionChange={() => undefined}
                          onRefresh={() =>
                            void handleBatchPositionRefresh(item.position_snapshot_id)
                          }
                          positionLabel={itemLabel}
                          preview={previewValue}
                          readOnly={readOnly || retiredPreview}
                          versionDisabled={true}
                          selectionCommand={selectionCommands[item.position_snapshot_id]}
                          onSelectionChange={(rows) =>
                            setSelectedGroups((current) =>
                              JSON.stringify(current[item.position_snapshot_id]) ===
                              JSON.stringify(rows)
                                ? current
                                : { ...current, [item.position_snapshot_id]: rows },
                            )
                          }
                        />
                      ) : (
                        <div
                          className={`inline-alert ${
                            item.status === "error" ? "inline-alert--warn" : "inline-alert--info"
                          }`}
                          role="status"
                        >
                          <TInvestBatchItemStatus item={item} />{" "}
                          {item.message ?? "Нет предпросмотра для позиции."}
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          ) : null}
        </Panel>

        <details open className={styles.individual}>
          <summary>Одна позиция · индивидуальное применение</summary>
          <Panel
            action={
              <Badge tone={month.status === "closed" ? "closed" : "draft"}>
                {labelOf(MONTH_STATUS_LABELS, month.status)}
              </Badge>
            }
            label="Контекст"
            title="Месяц, версия и позиция"
          >
            <div className="editor-grid">
              <Field htmlFor="payout-forecast-position" label="Позиция">
                <Select
                  disabled={loadingContext || applying}
                  id="payout-forecast-position"
                  onChange={(event) => {
                    setSelectedPositionId(event.target.value);
                    contextRevision.current += 1;
                    setPreview(null);
                    setPreviewMeta(null);
                    // B3: a pending single confirm must not survive a position
                    // change. Batch confirms stay independent of this selector.
                    setPendingApply((current) =>
                      current && current.batchPreviewId === null ? null : current,
                    );
                    setActionError(null);
                    setLastApplyResult(null);
                  }}
                  value={selectedPositionId}
                >
                  <option value="">— выбери позицию —</option>
                  {positions.map((position) => {
                    const account = accountById.get(position.account_id);
                    const instrument = instrumentById.get(position.instrument_id);
                    const type = instrument
                      ? labelOf(INSTRUMENT_TYPE_LABELS, instrument.instrument_type)
                      : "инструмент";
                    return (
                      <option key={position.id} value={position.id}>
                        {account?.name ?? "Неизвестный счёт"} ·{" "}
                        {instrument?.short_name === undefined
                          ? (instrument?.name ?? "Без названия")
                          : (instrument.short_name ?? "Без названия")}
                        {instrument?.ticker ? ` (${instrument.ticker})` : ""} · {type} ·{" "}
                        {formatQuantity(position.quantity)} шт.
                      </option>
                    );
                  })}
                </Select>
              </Field>
              <div className="stack-8">
                <span className="muted tiny">Версия прогноза</span>
                <strong>{version}</strong>
              </div>
            </div>
            <div className="toolbar">
              {manualEditorHref ? (
                <Link className="btn btn--ghost" to={manualEditorHref}>
                  Ручные выплаты этого месяца →
                </Link>
              ) : null}
              <span className="muted tiny">
                {expectedCount === null
                  ? "Ручные ожидаемые строки проверяются локально."
                  : `Ручных ожидаемых строк версии «${version}»: ${expectedCount}.`}
              </span>
            </div>
            {selectedPositionId && !loadingContext && positions.length === 0 ? (
              <EmptyState description="Добавь позицию в этом месяце." inline title="Нет позиций" />
            ) : null}
          </Panel>

          <PayoutPreviewPanel
            applying={applying}
            error={null}
            forecastVersion={forecastVersion}
            loading={previewLoading || batchLoading}
            onApply={(rows) => requestSingleApply(rows)}
            onForecastVersionChange={(value) => {
              handleVersionChange(value);
              setPreview(null);
              setPreviewMeta(null);
              setActionError(null);
              setLastApplyResult(null);
            }}
            onRefresh={() => void handlePreview()}
            positionLabel={positionLabel}
            preview={preview}
            readOnly={readOnly}
            versionDisabled={applying}
          />
        </details>
      </div>

      <ConfirmDialog
        open={pendingBulk !== null}
        busy={applying}
        title="Применить выбранные группы?"
        description={`${formatMonth(month.year, month.month)}, версия «${version}». ${pendingBulk?.map((group) => `${group.label}: ${group.rows.length} событий`).join("; ") ?? ""}. Группы применяются последовательно. При остановке подтверждённые изменения сохраняются; неопределённый запрос не повторяется.`}
        confirmLabel={`Подтвердить выбор (${pendingBulk?.length ?? 0} групп)`}
        cancelLabel="Отмена"
        onCancel={() => setPendingBulk(null)}
        onConfirm={() => {
          if (pendingBulk) void runSelection(pendingBulk, false);
        }}
      />
      <ConfirmDialog
        busy={applying}
        cancelLabel="Отмена"
        confirmLabel={`Применить (${pendingApply?.rows.length ?? 0})`}
        description={
          pendingApply
            ? `Применить ${pendingApply.rows.length} прогнозных событий T-Invest за ${formatMonth(month.year, month.month)} (версия «${pendingApply.previewVersion}»)? Календарь будет перечитан перед подтверждением.`
            : ""
        }
        onCancel={() => {
          if (!applying) setPendingApply(null);
        }}
        onConfirm={() => void confirmPendingApply()}
        open={pendingApply !== null}
        title="Применить прогнозные выплаты?"
      />
    </div>
  );
}

export default function UiV2PayoutForecastPage() {
  const [params] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const months = useQuery({
    queryKey: queryKeys.months,
    queryFn: ({ signal }) => listMonths(signal),
  });
  const selection = resolveMonthSelection(params.getAll("month"), months.data ?? []);
  const month = isQueryReady(months)
    ? selection.kind === "selected"
      ? selection.month
      : selection.kind === "automatic"
        ? latestClosedMonth(months.data ?? [])
        : null
    : null;
  const close = parseMonthlyCloseReturnContext(params);
  const latestClosed =
    month?.status === "closed" && latestClosedMonth(months.data ?? [])?.id === month.id;
  const currentForecast =
    latestClosed &&
    params.get("forecast") !== "history" &&
    !close &&
    payoutVersion(params) === "v1";
  const period = payoutSelection(params, month, !currentForecast, 12);
  const reportParams = new URLSearchParams(params);
  reportParams.delete("payoutMonth");
  reportParams.delete("payoutStart");
  const contextParams = new URLSearchParams(reportParams);
  contextParams.delete("payoutRange");
  contextParams.delete("payoutVersion");
  const alternateForecastParams = new URLSearchParams(params);
  alternateForecastParams.delete("payoutStart");
  alternateForecastParams.delete("payoutVersion");
  if (currentForecast) alternateForecastParams.set("forecast", "history");
  else alternateForecastParams.delete("forecast");
  const returnPath = close && close.monthId === month?.id ? monthlyCloseReturnPath(close) : null;
  const [payoutWriteActive, setPayoutWriteActive] = useState(false);
  const [statementWriteActive, setStatementWriteActive] = useState(false);
  const statementDisclosure = useRef<HTMLDetailsElement>(null);
  const [statementOutcomeByMonth, setStatementOutcomeByMonth] = useState<{
    monthId: number;
    outcome: AlfaStatementTransientOutcome;
  } | null>(null);
  const closeStepActive =
    close !== null && close.step === "actual_payouts" && close.monthId === month?.id;
  const statementOutcome =
    statementOutcomeByMonth?.monthId === month?.id
      ? (statementOutcomeByMonth?.outcome ?? null)
      : null;
  const handleStatementOutcome = useCallback(
    (next: AlfaStatementTransientOutcome | null) => {
      if (!closeStepActive || month === null) return;
      setStatementOutcomeByMonth(next ? { monthId: month.id, outcome: next } : null);
    },
    [closeStepActive, month],
  );
  useEffect(() => {
    if (location.hash !== "#statement-import" || !month || !statementDisclosure.current) return;
    const disclosure = statementDisclosure.current;
    disclosure.open = true;
    disclosure.scrollIntoView?.({ block: "start" });
  }, [location.hash, month]);
  const monthOptions = useMemo(() => {
    const rows = months.data ?? [];
    const fallback = latestClosedMonth(rows);
    return { rows, fallback };
  }, [months.data]);

  return (
    <UiV2Shell
      showRefresh={false}
      active="income"
      header={
        <ReportHeader title="Доходы">
          <ReportMonthSelect
            disabled={payoutWriteActive || statementWriteActive}
            id="payout-forecast-month"
            value={month?.id ?? ""}
            onChange={(event) =>
              navigate(
                `${location.pathname}?${withSelectedReturnMonth(reportParams, Number(event.target.value))}${location.hash}`,
              )
            }
          >
            <option value="" disabled>
              Выбери месяц
            </option>
            {(months.data ?? []).map((row) => (
              <option key={row.id} value={row.id}>
                {formatMonth(row.year, row.month)}
              </option>
            ))}
          </ReportMonthSelect>
        </ReportHeader>
      }
    >
      <IncomeTabs
        active="payouts"
        monthId={month?.id}
        overviewLink={
          month?.status === "closed" ? payoutLink("/v2/income", month.id, period) : undefined
        }
      />
      <section aria-label="Выплаты">
        <div className={styles.context}>
          {latestClosed && !close && (
            <Link to={`${location.pathname}?${alternateForecastParams}`}>
              {currentForecast ? "Прогноз на момент закрытия" : "Текущий прогноз"}
            </Link>
          )}
          {returnPath ? <Link to={returnPath}>Вернуться к закрытию</Link> : null}
          {!returnPath && close ? (
            <span className="muted tiny" role="status">
              Контекст закрытия относится к другому месяцу и скрыт.
            </span>
          ) : null}
        </div>
        {months.isError ? (
          <UiV2Notice title="Не удалось загрузить месяцы" retry={() => void months.refetch()}>
            Попробуй перечитать список.
          </UiV2Notice>
        ) : !isQueryReady(months) ? (
          <UiV2Loading label="Загружаем месяцы…" />
        ) : !month ? (
          <UiV2Notice title="Месяц не выбран">
            Выбери доступный месяц.
            {monthOptions.fallback
              ? ` Последний доступный: ${formatMonth(monthOptions.fallback.year, monthOptions.fallback.month)}.`
              : ""}
          </UiV2Notice>
        ) : (
          <>
            <DataMonthContext month={month} automatic={selection.kind === "automatic"} />
            <div inert={statementWriteActive}>
              <PayoutForecastTool
                key={`${month.id}:${contextParams}`}
                period={period}
                writeActive={payoutWriteActive}
                monthId={month.id}
                currentForecast={currentForecast}
                onApplyingChange={setPayoutWriteActive}
                close={close && close.monthId === month.id ? close : null}
              />
            </div>
            <details
              className={styles.individual}
              id="statement-import"
              inert={payoutWriteActive}
              key={month.id}
              ref={statementDisclosure}
            >
              <summary>Импорт выписок (старый)</summary>
              <UiV2StatementImportSection
                closeStepActive={closeStepActive}
                month={month}
                onApplyingChange={setStatementWriteActive}
                onOutcome={handleStatementOutcome}
                outcome={statementOutcome}
                returnPath={returnPath}
              />
            </details>
          </>
        )}
      </section>
    </UiV2Shell>
  );
}
