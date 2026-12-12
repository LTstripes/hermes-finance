import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { listAccounts } from "../../api/accounts";
import { listBrokerIdentityMappings } from "../../api/brokerIdentityMappings";
import {
  acceptBrokerSourceFunding,
  acceptBrokerSourceOperation,
  accountFor,
  confirmBrokerSourceFunding,
  type BrokerWorkflowResult,
  type BrokerSourceFundingReview,
  payoutCountLabel,
  processBrokerMonthlyFiles,
} from "../../api/brokerMonthlyWorkflow";
import {
  type BrokerSource,
  type BrokerSourceIssue,
  type BrokerSourceOperation,
  type BrokerSources,
  brokerFileIdentity,
  declineSourceMoneyOperation,
  deleteBrokerSourceFile,
  linkBrokerSourceInstrument,
  readBrokerSources,
  uploadBrokerSources,
} from "../../api/brokerSources";
import { listCashBalances } from "../../api/cash";
import { listInstruments } from "../../api/instruments";
import { listInvestmentFlows } from "../../api/investmentFlows";
import { listPositions } from "../../api/positions";
import type { MonthChecklistStep } from "../../api/monthCloseWorkflow";
import { readSourceIntake, type SourceIntake } from "../../api/sourceIntake";
import type { CloseReadinessItem, ReportingMonth } from "../../api/types";
import { formatDate, formatMoney } from "../../lib/format";
import { brokerSourceTitle } from "../../lib/ownerCopy";
import { UNAVAILABLE_REASON } from "../../lib/reasonCopy";
import workspaceStyles from "../../ui-v2/UiV2MonthWorkspace.module.css";
import { confirmStatementApply } from "../../ui-v2/UiV2StatementImportSection";
import { SavedInvestmentReports } from "../SavedInvestmentReports";
import { SourceReportPreviewPanel } from "../SourceReportPreviewPanel";
import { StatementImportPanel } from "../StatementImportPanel";
import { Button, ConfirmDialog } from "../ui";
import { brokerMonthQuery } from "./BrokerMonthReview";
import { closedFindingCopy, brokerIntakeCopy as copy } from "./ownerCopy";
import styles from "./SourceIntakeUpload.module.css";

type Original = { file: File; document_sha256: string; filename_digest: string };
type Attempt = { originals: Original[]; requestId: string };
const matches = (item: BrokerSource, original: Original) =>
  item.document_sha256 === original.document_sha256 &&
  item.filename_digest === original.filename_digest;

function fundingAttemptKey(
  monthId: number,
  source: BrokerSource,
  operation: BrokerSourceOperation,
) {
  if (source.intake_id === null) return null;
  return `broker-source-funding:${monthId}:${source.intake_id}:${operation.occurrence.import_id}:${operation.occurrence.ordinal}`;
}

function fundingAttemptId(monthId: number, source: BrokerSource, operation: BrokerSourceOperation) {
  const key = fundingAttemptKey(monthId, source, operation);
  if (!key) return crypto.randomUUID().replaceAll("-", "");
  const saved = window.sessionStorage.getItem(key);
  if (saved) return saved;
  const created = crypto.randomUUID().replaceAll("-", "");
  window.sessionStorage.setItem(key, created);
  return created;
}

function clearFundingAttempt(
  monthId: number,
  source: BrokerSource,
  operation: BrokerSourceOperation,
) {
  const key = fundingAttemptKey(monthId, source, operation);
  if (key) window.sessionStorage.removeItem(key);
}

function validIsin(value: string | null | undefined): value is string {
  return typeof value === "string" && /^[A-Z]{2}[A-Z0-9]{9}[0-9]$/.test(value);
}

function InlineInstrumentLink({
  monthId,
  operation,
  busy,
  hasOriginal,
  onLink,
}: {
  monthId: number;
  operation: BrokerSourceOperation;
  busy: boolean;
  hasOriginal: boolean;
  onLink: (instrumentId: number) => void;
}) {
  const accountId = operation.account_id;
  const catalog = useQuery({
    queryKey: ["broker-source-instrument-link-catalog"],
    queryFn: ({ signal }) => listInstruments({ active: true }, signal),
    networkMode: "always",
    retry: 1,
  });
  const positions = useQuery({
    queryKey: ["broker-source-instrument-link-positions", monthId, accountId],
    queryFn: ({ signal }) => listPositions(monthId, accountId ?? undefined, signal),
    enabled: accountId !== null,
    networkMode: "always",
    retry: 1,
  });
  const [selectedId, setSelectedId] = useState("");
  const validCatalog = (catalog.data ?? []).filter(
    (instrument) =>
      instrument.is_active &&
      validIsin(instrument.isin) &&
      (instrument.currency ?? "").trim().toUpperCase() === "RUB",
  );
  const expectedType = operation.classification === "coupon" ? "bond" : "stock";
  const matchingType = validCatalog.filter(
    (instrument) => instrument.instrument_type === expectedType,
  );
  const choices = matchingType;
  const holdingsLabel = expectedType === "bond" ? "Облигации этого счёта" : "Акции этого счёта";
  const heldIds = new Set((positions.data ?? []).map((position) => position.instrument_id));
  const holdings = choices.filter((instrument) => heldIds.has(instrument.id));
  const others = choices.filter((instrument) => !heldIds.has(instrument.id));
  const selected = choices.find((instrument) => String(instrument.id) === selectedId);

  return (
    <div className={styles.instrumentLink}>
      {catalog.isError ? (
        <p>Не удалось загрузить каталог бумаг.</p>
      ) : catalog.isPending ? (
        <p>Загружаем каталог бумаг…</p>
      ) : choices.length === 0 ? (
        <p>
          {expectedType === "bond"
            ? "Нет активных облигаций с корректным ISIN."
            : "Нет активных акций с корректным ISIN."}
        </p>
      ) : (
        <>
          <label>
            Бумага
            <select
              aria-label="Бумага для сопоставления"
              value={selectedId}
              onChange={(event) => setSelectedId(event.target.value)}
              disabled={busy || catalog.isPending}
            >
              <option value="">Выбери бумагу</option>
              {holdings.length > 0 && (
                <optgroup label={holdingsLabel}>
                  {holdings.map((instrument) => (
                    <option key={instrument.id} value={instrument.id}>
                      {instrument.name} · {instrument.isin}
                    </option>
                  ))}
                </optgroup>
              )}
              {others.length > 0 && (
                <optgroup label="Остальные бумаги каталога">
                  {others.map((instrument) => (
                    <option key={instrument.id} value={instrument.id}>
                      {instrument.name} · {instrument.isin}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </label>
          <Button
            type="button"
            variant="primary"
            size="sm"
            disabled={busy || !selected}
            onClick={() => selected && onLink(selected.id)}
          >
            {hasOriginal ? "Привязать и записать" : "Привязать бумагу"}
          </Button>
        </>
      )}
    </div>
  );
}

function Issue({ issue, onResolve }: { issue: BrokerSourceIssue; onResolve?: () => void }) {
  const message = brokerSourceTitle(issue.code);
  return (
    <li>
      {(issue.name || issue.isin) && <strong>{issue.name || issue.isin}. </strong>}
      {issue.source_account && `Счёт ${issue.source_account}. `}
      {issue.date && `${formatDate(issue.date.slice(0, 10))}. `}
      {issue.section === "money"
        ? "Денежная операция. "
        : issue.section === "trades"
          ? "Сделка. "
          : ""}
      {issue.quantity != null && `Количество: ${issue.quantity}. `}
      {issue.amount != null &&
        `Сумма: ${formatMoney(issue.amount, { currency: issue.currency ?? "валюта неизвестна" })}. `}
      {issue.code === "source_intake_receipt_authority_changed"
        ? "Сохранённое решение больше не соответствует данным. Сверь изменения перед новым подтверждением."
        : issue.code === "5_UFSR_unsupported"
          ? "Служебный раздел выписки не удалось разобрать. Сверь исходный файл."
          : message === UNAVAILABLE_REASON
            ? "Не удалось однозначно разобрать данные. Открой их и сверь с выпиской."
            : message}
      {onResolve && (
        <Button type="button" variant="secondary" onClick={onResolve}>
          Открыть решение по этой операции
        </Button>
      )}
    </li>
  );
}

export function BrokerSourcesIntake({
  month,
  disabled = false,
  step,
  accountByIntake,
  children,
  monthReview,
  reviewDisabled = false,
  readinessRemarks = [],
  reportXmlFiles,
  onXmlFilesChange,
  onSaved,
  onReview,
  onPendingChange,
  onDirtyChange,
}: {
  month: Pick<ReportingMonth, "id" | "year" | "month" | "status">;
  disabled?: boolean;
  step?: MonthChecklistStep;
  accountByIntake?: Record<number, number | null>;
  children?: ReactNode;
  monthReview?: ReactNode;
  reviewDisabled?: boolean;
  readinessRemarks?: CloseReadinessItem[];
  reportXmlFiles?: File[];
  onXmlFilesChange?: (files: File[]) => void;
  onSaved: (file: File, intake: SourceIntake) => void;
  onReview: (id: number, autoPreview?: boolean) => void;
  onPendingChange?: (pending: boolean) => void;
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const client = useQueryClient();
  const mounted = useRef(true);
  const running = useRef(false);
  const [busy, setBusy] = useState(false);
  const [proofPending, setProofPending] = useState(false);
  const [xmlFiles, setXmlFiles] = useState<File[]>([]);
  const [applying, setApplying] = useState(false);
  const [uncertain, setUncertain] = useState<Attempt | null>(null);
  const [retry, setRetry] = useState<Attempt | null>(null);
  const [messages, setMessages] = useState<string[]>([]);
  const [workflow, setWorkflow] = useState<BrokerWorkflowResult | null>(null);
  const [finishPdf, setFinishPdf] = useState(false);
  const [deleteFile, setDeleteFile] = useState<BrokerSource | null>(null);
  const [deletingProof, setDeletingProof] = useState(false);
  const [decliningOperation, setDecliningOperation] = useState<string | null>(null);
  const [acceptingOperation, setAcceptingOperation] = useState<string | null>(null);
  const [fundingConfirmation, setFundingConfirmation] = useState<{
    review: BrokerSourceFundingReview;
    source: BrokerSource;
    operation: BrokerSourceOperation;
    requestId: string;
  } | null>(null);
  const [fundingAttestation, setFundingAttestation] = useState({
    externalSourceConfirmed: false,
    debitAccountConfirmed: false,
    postingDateConfirmed: false,
    amountDirectionConfirmed: false,
  });
  const [confirmingFunding, setConfirmingFunding] = useState(false);
  const [pendingOperation, setPendingOperationState] = useState<{
    source: BrokerSource;
    operation: BrokerSourceOperation;
    mode?: "external_deposit";
    expectedInstrumentId?: number;
  } | null>(null);
  const pendingOperationRef = useRef<{
    source: BrokerSource;
    operation: BrokerSourceOperation;
    mode?: "external_deposit";
    expectedInstrumentId?: number;
  } | null>(null);
  const pendingOperationPrompt = useRef<HTMLParagraphElement>(null);
  function setPendingOperation(
    next: {
      source: BrokerSource;
      operation: BrokerSourceOperation;
      mode?: "external_deposit";
      expectedInstrumentId?: number;
    } | null,
  ) {
    pendingOperationRef.current = next;
    setPendingOperationState(next);
  }
  function requestPendingOperationXml() {
    window.requestAnimationFrame(() =>
      pendingOperationPrompt.current?.scrollIntoView?.({ behavior: "smooth", block: "center" }),
    );
    uploadInput.current?.click();
  }
  const [pdf, setPdf] = useState<{ file: File; key: number } | null>(null);
  const [investmentFiles, setInvestmentFiles] = useState<Original[]>([]);
  const [investmentPdf, setInvestmentPdf] = useState<File | null>(null);
  const investmentStep = useRef<HTMLElement>(null);
  const uploadInput = useRef<HTMLInputElement>(null);
  const technicalDetails = useRef<HTMLDetailsElement>(null);
  const originals = useRef<Original[]>([]);
  const query = useQuery({
    queryKey: ["broker-sources", month.id],
    queryFn: async ({ signal }) => {
      const result = await readBrokerSources(month.id, signal);
      if (result.reporting_month_id !== month.id || !Array.isArray(result.items))
        throw new Error(copy.readFailed);
      return result;
    },
    networkMode: "always",
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  const accounts = useQuery({
    queryKey: ["broker-source-pdf-accounts", month.id],
    queryFn: ({ signal }) => listAccounts(signal),
    enabled: true,
    networkMode: "always",
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  const mappings = useQuery({
    queryKey: ["broker-identity-mappings", "alfa_mybroker"],
    queryFn: ({ signal }) => listBrokerIdentityMappings("alfa_mybroker", signal),
    networkMode: "always",
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  const batches = useQuery({
    ...brokerMonthQuery(month.id),
    networkMode: "always",
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  const instruments = useQuery({
    queryKey: ["broker-source-pdf-instruments", month.id],
    queryFn: ({ signal }) => listInstruments({ active: true }, signal),
    enabled: pdf !== null,
    networkMode: "always",
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    onPendingChange?.(
      busy ||
        applying ||
        proofPending ||
        uncertain !== null ||
        confirmingFunding ||
        acceptingOperation !== null,
    );
    return () => onPendingChange?.(false);
  }, [
    busy,
    applying,
    proofPending,
    uncertain,
    confirmingFunding,
    acceptingOperation,
    onPendingChange,
  ]);
  useEffect(() => {
    onDirtyChange?.(pdf !== null || fundingConfirmation !== null);
    return () => onDirtyChange?.(false);
  }, [pdf, fundingConfirmation, onDirtyChange]);
  useEffect(() => {
    const input = uploadInput.current;
    if (!input || !pendingOperation) return;
    const handleCancel = () => {
      if (!mounted.current) return;
      window.requestAnimationFrame(() =>
        pendingOperationPrompt.current?.scrollIntoView?.({ behavior: "smooth", block: "center" }),
      );
    };
    input.addEventListener("cancel", handleCancel);
    return () => input.removeEventListener("cancel", handleCancel);
  }, [pendingOperation]);

  // The one-result summary is rebuilt from authoritative saved reads after a
  // page reload. It never turns a stored source or stale proof into a write.
  useEffect(() => {
    if (
      workflow ||
      query.isPending ||
      query.isFetching ||
      batches.isPending ||
      batches.isFetching ||
      accounts.isPending ||
      mappings.isPending ||
      !query.data ||
      !batches.data ||
      !accounts.data ||
      !mappings.data
    )
      return;
    let active = true;
    void (async () => {
      const saved = query.data.items;
      if (!saved.length) return;
      const latestXml = new Map<string, BrokerSource>();
      for (const item of [...saved].sort((a, b) => (b.intake_id ?? 0) - (a.intake_id ?? 0))) {
        if (item.kind !== "mybroker_xml") continue;
        const storedId =
          (item.intake_id === null ? null : accountByIntake?.[item.intake_id]) ?? item.account_id;
        const account = accountFor(
          { ...item, account_id: storedId ?? null },
          mappings.data,
          accounts.data,
        );
        const key = account ? `account:${account.id}` : item.slot;
        if (!latestXml.has(key)) latestXml.set(key, item);
      }
      const reports = saved.filter((item) => item.kind === "investment_pdf");
      const incomeReports = [
        ...new Map(
          saved
            .filter((item) => item.kind === "income_pdf")
            .sort((a, b) => (b.receipt_seq ?? 0) - (a.receipt_seq ?? 0))
            .map((item) => [item.slot, item] as const),
        ).values(),
      ];
      const files: BrokerWorkflowResult["files"] = [];
      for (const item of latestXml.values()) {
        const receipt = batches.data.find(
          (batch) => batch.accepted.document?.document_sha256 === item.document_sha256,
        );
        if (!receipt) {
          files.push({
            name: item.filename || "XML-выписка",
            status: item.operation_issues?.length ? "partial" : "saved",
            summary: "Оригинал сохранён; финансовая запись для этой версии не подтверждена.",
            intakeId: item.intake_id ?? undefined,
            operationIssues: item.operation_issues ?? [],
          });
          continue;
        }
        let endingCash: string | null =
          receipt.accepted.cash_reconciliation?.statement_amount ?? null;
        let payouts = "не подтверждены чтением";
        try {
          const [cashRows, flows] = await Promise.all([
            listCashBalances(month.id),
            listInvestmentFlows(month.id, receipt.account_id),
          ]);
          const balance = cashRows.find((row) => row.id === receipt.accepted.cash_id);
          if (balance)
            endingCash =
              typeof balance.amount === "string" ? balance.amount : balance.amount.amount;
          payouts = payoutCountLabel(
            flows.filter((flow) => flow.flow_type === "coupon" || flow.flow_type === "dividend")
              .length,
          );
        } catch {
          // Keep only the values confirmed by the exact saved receipt.
        }
        const account = accounts.data.find((row) => row.id === receipt.account_id);
        const declinedOperations =
          item.money_decisions?.filter(
            (choice) => choice.classification === "unknown" && choice.status === "confirmed",
          ).length ?? 0;
        const operationIssues = item.operation_issues ?? [];
        if (operationIssues.length) payouts = "Требует проверки";
        files.push({
          name: item.filename || "XML-выписка",
          intakeId: item.intake_id ?? undefined,
          status: operationIssues.length ? "partial" : "processed",
          summary: `Счёт «${account?.name ?? "определённый счёт"}»: позиции ${receipt.accepted.position_ids.length}; остаток ${endingCash == null ? "не подтверждён" : `${endingCash} ₽`}; сделки ${receipt.accepted.trade_ids.length}; выплаты ${payouts}${declinedOperations ? `; отклонено операций: ${declinedOperations}` : ""}.`,
          ...(item.review_issues?.length ? { issues: item.review_issues } : {}),
          ...(operationIssues.length ? { operationIssues } : {}),
          accountId: receipt.account_id,
          accountName: account?.name ?? "Счёт",
          positions: receipt.accepted.position_ids.length,
          trades: receipt.accepted.trade_ids.length,
          endingCash,
          payouts,
        });
      }
      if (reports.length) {
        const pdfRows = reports.reduce((total, item) => total + (item.row_count ?? 0), 0);
        const pdfMatched = reports.reduce((total, item) => total + (item.accepted_count ?? 0), 0);
        const xmlPayouts = reports.reduce((total, item) => total + (item.xml_count ?? 0), 0);
        const xmlLinked = reports.reduce((total, item) => total + (item.xml_linked_count ?? 0), 0);
        const stale = reports.some((item) => item.proof_state === "stale");
        const invalidPayoutRows = reports.some((item) =>
          item.exceptions.includes("pdf_payout_row_invalid"),
        );
        const countsAvailable = reports.every(
          (item) =>
            item.accepted_count != null && item.xml_count != null && item.xml_linked_count != null,
        );
        const complete =
          !invalidPayoutRows &&
          countsAvailable &&
          pdfMatched === pdfRows &&
          xmlLinked === xmlPayouts;
        files.push({
          name:
            reports.length === 1
              ? reports[0].filename || "Инвестиционный PDF"
              : "Инвестиционные PDF",
          status: stale || !complete ? "partial" : "processed",
          summary: invalidPayoutRows
            ? "Сверка неполная: в инвестиционном PDF есть неразборчивые строки выплат."
            : stale
              ? `Сверка PDF устарела после изменения источника; текущее число связей не подтверждено (${pdfRows} строк в отчётах).`
              : countsAvailable
                ? `Сверка выплат по ${reports.length} PDF: PDF ${pdfMatched}/${pdfRows} строк; XML ${xmlLinked}/${xmlPayouts} выплат связаны. Это сверка, не денежная запись.`
                : "Сверка PDF сохранена, но число совпадений ещё не подтверждено. Это сверка, не денежная запись.",
        });
      }
      for (const item of incomeReports) {
        const accepted = item.accepted_count ?? 0;
        const count = item.row_count ?? 0;
        files.push({
          name: item.filename || "Депозитарный PDF",
          status: count > 0 && accepted === count ? "processed" : "partial",
          summary:
            count > 0 && accepted === count
              ? `Депозитарный PDF: ${accepted}/${count} записей подтверждены. Это доказательство выплат, денежные записи проверяются отдельно.`
              : `Депозитарный PDF: подтверждено ${accepted}/${count}; оставшиеся строки требуют сверки.`,
        });
      }
      if (!active || !files.length) return;
      const processedCount = files.filter((file) => file.status === "processed").length;
      const failedCount = files.filter((file) => file.status === "failed").length;
      const partialCount = files.filter((file) => file.status === "partial").length;
      const unconfirmedCount = files.filter((file) => file.status === "unconfirmed").length;
      const partial = processedCount !== files.length;
      setWorkflow({
        status: unconfirmedCount ? "unconfirmed" : partial ? "partial" : "success",
        title: unconfirmedCount
          ? "Результат записи не подтверждён"
          : partial
            ? "Выписки обработаны частично"
            : "Выписки успешно обработаны",
        summary: `${processedCount}/${files.length} файлов получили проверенный финансовый результат${failedCount ? `; ${failedCount} не сохранено` : ""}${partialCount ? `; ${partialCount} требуют разбора` : ""}${unconfirmedCount ? `; ${unconfirmedCount} результатов записи не подтверждено чтением` : ""}.`,
        files,
      });
    })();
    return () => {
      active = false;
    };
  }, [
    workflow,
    query.isPending,
    query.isFetching,
    query.data,
    batches.isPending,
    batches.isFetching,
    batches.data,
    accounts.isPending,
    accounts.data,
    mappings.isPending,
    mappings.data,
    month.id,
    accountByIntake,
  ]);

  async function retain(result: BrokerSources, attempt: Attempt) {
    if (result.reporting_month_id !== month.id) throw new Error(copy.readFailed);
    for (const original of attempt.originals) {
      const item = result.items.find((value) => matches(value, original));
      if (!item) continue;
      if (item.intake_id !== null) {
        const intake = await readSourceIntake(item.intake_id);
        if (intake.document_sha256 !== item.document_sha256 || intake.head_seq < item.head_seq)
          throw new Error(copy.readFailed);
        if (!mounted.current) return;
        onSaved(original.file, intake);
      }
      originals.current = [
        ...originals.current.filter((value) => value.document_sha256 !== original.document_sha256),
        original,
      ];
    }
    if (!mounted.current) return;
    const selected = new Set<string>();
    const savedXml = [...result.items]
      .sort((a, b) => (b.intake_id ?? 0) - (a.intake_id ?? 0))
      .filter((item) => {
        if (item.kind !== "mybroker_xml" || selected.has(item.slot)) return false;
        selected.add(item.slot);
        return true;
      })
      .flatMap((item) => originals.current.find((original) => matches(item, original))?.file ?? []);
    if (savedXml.length) {
      setXmlFiles(savedXml);
      onXmlFilesChange?.(savedXml);
    }
    client.setQueryData(["broker-sources", month.id], result);
    await client.invalidateQueries({ queryKey: ["source-intakes"] });
  }
  async function submit(attempt: Attempt) {
    if (running.current || disabled || proofPending || month.status === "closed" || pdf) return;
    running.current = true;
    setBusy(true);
    setMessages([]);
    try {
      const ack = await uploadBrokerSources(
        month.id,
        attempt.originals.map((value) => value.file),
        attempt.requestId,
      );
      if (ack.reporting_month_id !== month.id || ack.results.length !== attempt.originals.length)
        throw new Error(copy.readFailed);
      const result = await readBrokerSources(month.id);
      for (const row of ack.results) {
        const original = attempt.originals[row.index];
        if (!original || (row.item && !result.items.some((value) => matches(value, original))))
          throw new Error(copy.readFailed);
      }
      await retain(result, attempt);
      if (!mounted.current) return;
      const routed = ack.results
        .filter((row) => row.error?.code === "broker_source_investment_pdf")
        .map((row) => attempt.originals[row.index]);
      if (routed.length) {
        const reports = [
          ...new Map(routed.map((value) => [value.document_sha256, value])).values(),
        ];
        setInvestmentFiles(reports);
        setInvestmentPdf(reports.length === 1 ? reports[0].file : null);
      }
      const failed = ack.results.filter(
        (row) => row.error && row.error.code !== "broker_source_investment_pdf",
      );
      if (failed.length) {
        setWorkflow({
          status: "partial",
          title: "Часть файлов не сохранена",
          summary: `${failed.length} файлов не сохранено.`,
          files: failed.map((row) => ({
            name: attempt.originals[row.index].file.name,
            status: "failed",
            summary: row.error?.message ?? copy.readFailed,
          })),
        });
      }
      setRetry(
        failed.length
          ? { ...attempt, originals: failed.map((row) => attempt.originals[row.index]) }
          : null,
      );
      setMessages([]);
      try {
        const processed = await processBrokerMonthlyFiles(
          month,
          attempt.originals.map((original) => original.file),
          result,
          ack.results,
        );
        try {
          const refreshed = await readBrokerSources(month.id);
          if (refreshed.reporting_month_id === month.id) {
            client.setQueryData(["broker-sources", month.id], refreshed);
            for (const row of processed.files) {
              const item = refreshed.items.find(
                (candidate) => candidate.intake_id !== null && candidate.intake_id === row.intakeId,
              );
              if (item?.kind !== "mybroker_xml") continue;
              const issues = (item.operation_issues ?? []).map((operation) => ({
                ...operation,
                declined: item.money_decisions?.some(
                  (choice) =>
                    choice.ordinal === operation.occurrence.ordinal &&
                    choice.classification === "unknown" &&
                    choice.status === "confirmed",
                ),
              }));
              row.operationIssues = issues;
              if (issues.length > 0) {
                row.status = "partial";
                row.payouts = "Требует проверки";
              } else if (row.payouts === "Требует проверки") {
                if (row.accountId != null) {
                  try {
                    const flows = await listInvestmentFlows(month.id, row.accountId);
                    row.payouts = payoutCountLabel(
                      flows.filter(
                        (flow) => flow.flow_type === "coupon" || flow.flow_type === "dividend",
                      ).length,
                    );
                  } catch {
                    row.payouts = "не подтверждены чтением";
                  }
                }
                if (!row.details?.length && !row.issues?.length) row.status = "processed";
              }
            }
          }
        } catch {
          // The workflow's exact write readbacks remain visible if source-list refresh is down.
        }
        setWorkflow(processed);
        // BrokerMonth/Money/proof writes happen after the initial upload GET.
        // Refresh the persisted file list only after those writers finish so a
        // newly current PDF proof does not remain displayed as stale in cache.
        await Promise.all([
          client.invalidateQueries({ queryKey: ["broker-sources", month.id] }),
          client.invalidateQueries({ queryKey: ["broker-months", month.id] }),
          client.invalidateQueries({ queryKey: ["broker-identity-mappings", "alfa_mybroker"] }),
        ]);
      } catch (error) {
        setWorkflow({
          status: "unconfirmed",
          title: "Результат записи не подтверждён",
          summary: "Оригиналы сохранены; точное чтение финансового результата не завершилось.",
          files: attempt.originals.map(({ file }) => ({
            name: file.name,
            status: "unconfirmed",
            unconfirmed: "финансовые записи",
            summary: error instanceof Error ? error.message : copy.readFailed,
          })),
        });
        await client.invalidateQueries({ queryKey: ["broker-sources", month.id] });
      }
      setUncertain(null);
    } catch {
      if (mounted.current) {
        setUncertain(attempt);
        setMessages([copy.uncertain]);
      }
    } finally {
      running.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  async function recover() {
    if (!uncertain || running.current) return;
    running.current = true;
    setBusy(true);
    try {
      const result = await readBrokerSources(month.id);
      await retain(result, uncertain);
      if (!mounted.current) return;
      const missing = uncertain.originals.filter(
        (original) => !result.items.some((item) => matches(item, original)),
      );
      setRetry(missing.length ? { ...uncertain, originals: missing } : null);
      setUncertain(null);
      setMessages([missing.length ? copy.missing : copy.recovered]);
    } catch {
      if (mounted.current) setMessages([copy.readFailed]);
    } finally {
      running.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  async function choose(files: File[]) {
    if (
      !files.length ||
      running.current ||
      disabled ||
      proofPending ||
      uncertain ||
      pdf ||
      month.status === "closed"
    )
      return;
    // Digesting is included in the pending lifetime; a second drop cannot race it.
    running.current = true;
    setBusy(true);
    try {
      setWorkflow(null);
      const selected = await Promise.all(
        files.map(async (file) => ({ file, ...(await brokerFileIdentity(file)) })),
      );
      if (!mounted.current) return;
      running.current = false;
      await submit({ originals: selected, requestId: crypto.randomUUID() });
    } catch {
      if (mounted.current) setMessages([copy.fileReadFailed]);
    } finally {
      running.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  const items = !query.isError ? (query.data?.items ?? []) : [];
  const blocked =
    disabled ||
    busy ||
    applying ||
    proofPending ||
    !!uncertain ||
    !!pdf ||
    acceptingOperation !== null;
  async function applyOperation(
    source: BrokerSource,
    operation: NonNullable<BrokerSource["operation_issues"]>[number],
    file: File,
    mode?: "external_deposit",
    allowBusy = false,
    expectedInstrumentId?: number,
  ) {
    if ((!allowBusy && (blocked || acceptingOperation)) || month.status !== "draft") return;
    const key = `${source.intake_id}:${operation.occurrence.ordinal}`;
    setAcceptingOperation(key);
    setMessages([]);
    try {
      if (mode === "external_deposit") {
        const result = await acceptBrokerSourceFunding(month.id, source, operation, file);
        if (result.status === "confirmation_required") {
          setFundingAttestation({
            externalSourceConfirmed: false,
            debitAccountConfirmed: false,
            postingDateConfirmed: false,
            amountDirectionConfirmed: false,
          });
          setFundingConfirmation({
            review: result.review,
            source,
            operation,
            requestId: fundingAttemptId(month.id, source, operation),
          });
          return;
        }
      } else
        await acceptBrokerSourceOperation(month.id, source, operation, file, expectedInstrumentId);
      await refreshAcceptedOperation(source, operation);
      if (mode === "external_deposit") clearFundingAttempt(month.id, source, operation);
    } catch (error) {
      setMessages([error instanceof Error ? error.message : copy.readFailed]);
    } finally {
      setAcceptingOperation(null);
      setPendingOperation(null);
    }
  }
  async function refreshAcceptedOperation(source: BrokerSource, operation: BrokerSourceOperation) {
    const refreshed = await readBrokerSources(month.id);
    if (refreshed.reporting_month_id !== month.id) throw new Error(copy.readFailed);
    const updated = refreshed.items.find((item) => item.intake_id === source.intake_id);
    if (
      updated?.operation_issues?.some(
        (row) =>
          row.occurrence.import_id === operation.occurrence.import_id &&
          row.occurrence.ordinal === operation.occurrence.ordinal,
      )
    )
      throw new Error("Независимое чтение ещё показывает эту операцию как нерешённую.");
    client.setQueryData(["broker-sources", month.id], refreshed);
    setWorkflow(null);
    await Promise.all([
      client.invalidateQueries({ queryKey: ["broker-sources", month.id] }),
      client.invalidateQueries({ queryKey: ["broker-months", month.id] }),
      client.invalidateQueries({ queryKey: ["source-intakes"] }),
    ]);
  }
  async function confirmExternalFunding() {
    const pending = fundingConfirmation;
    if (
      !pending ||
      confirmingFunding ||
      month.status !== "draft" ||
      !fundingAttestation.externalSourceConfirmed ||
      !fundingAttestation.debitAccountConfirmed ||
      !fundingAttestation.postingDateConfirmed ||
      !fundingAttestation.amountDirectionConfirmed
    )
      return;
    setConfirmingFunding(true);
    setAcceptingOperation(`${pending.source.intake_id}:${pending.operation.occurrence.ordinal}`);
    setMessages([]);
    try {
      await confirmBrokerSourceFunding(pending.review, fundingAttestation, pending.requestId);
      await refreshAcceptedOperation(pending.source, pending.operation);
      clearFundingAttempt(month.id, pending.source, pending.operation);
      setFundingConfirmation(null);
    } catch (error) {
      setMessages([error instanceof Error ? error.message : copy.readFailed]);
    } finally {
      setConfirmingFunding(false);
      setAcceptingOperation(null);
    }
  }
  async function acceptFromSource(
    source: BrokerSource,
    operation: NonNullable<BrokerSource["operation_issues"]>[number],
  ) {
    if (operation.action !== "accept") {
      openManualReview(source, true);
      return;
    }
    const original = originals.current.find((candidate) => matches(source, candidate));
    if (original) {
      await applyOperation(source, operation, original.file);
      return;
    }
    setPendingOperation({
      source,
      operation,
      expectedInstrumentId: operation.instrument_id ?? undefined,
    });
    setMessages([
      "Выбери тот же XML-файл с прежним именем: после сверки будет принята только эта операция.",
    ]);
    requestPendingOperationXml();
  }
  async function onSelectedFiles(files: File[]) {
    const activeOperation = pendingOperationRef.current ?? pendingOperation;
    if (!activeOperation) {
      await choose(files);
      return;
    }
    if (files.length !== 1) {
      setMessages(["Для принятия выбери один XML-файл."]);
      return;
    }
    try {
      const file = files[0];
      const identity = await brokerFileIdentity(file);
      const currentOperation = pendingOperationRef.current;
      if (
        !currentOperation ||
        currentOperation.source.intake_id !== activeOperation.source.intake_id ||
        currentOperation.operation.occurrence.import_id !==
          activeOperation.operation.occurrence.import_id ||
        currentOperation.operation.occurrence.ordinal !==
          activeOperation.operation.occurrence.ordinal ||
        currentOperation.mode !== activeOperation.mode ||
        currentOperation.expectedInstrumentId !== activeOperation.expectedInstrumentId
      )
        return;
      if (
        identity.document_sha256 !== activeOperation.source.document_sha256 ||
        identity.filename_digest !== activeOperation.source.filename_digest
      ) {
        setMessages([
          "Выбран другой файл. Операция не записана; выбери исходный XML с прежним именем.",
        ]);
        return;
      }
      originals.current = [
        ...originals.current.filter((candidate) => !matches(activeOperation.source, candidate)),
        { file, ...identity },
      ];
      await applyOperation(
        activeOperation.source,
        activeOperation.operation,
        file,
        activeOperation.mode,
        false,
        activeOperation.expectedInstrumentId,
      );
    } catch (error) {
      setMessages([error instanceof Error ? error.message : copy.fileReadFailed]);
    }
  }
  function recognizedAccount(item: BrokerSource) {
    if (!accounts.data) return undefined;
    const storedId =
      (item.intake_id === null ? null : accountByIntake?.[item.intake_id]) ?? item.account_id;
    return (
      accountFor({ ...item, account_id: storedId ?? null }, mappings.data ?? [], accounts.data) ??
      undefined
    );
  }
  const slotLabel = (item: BrokerSource) => {
    if (item.kind === "income_pdf") return "Депозитарный PDF";
    if (item.kind === "investment_pdf") return "Инвестиционный отчёт PDF";
    const account = recognizedAccount(item);
    return account ? `XML-выписка · ${account.name}` : "XML-выписка";
  };
  const groups = new Map<string, BrokerSource[]>();
  for (const item of [...items].sort((a, b) => (b.intake_id ?? 0) - (a.intake_id ?? 0))) {
    if (item.kind !== "mybroker_xml") continue;
    const account = recognizedAccount(item);
    const key = account ? `account:${account.id}` : item.slot;
    const versions = groups.get(key) ?? [];
    versions.push(item);
    groups.set(key, versions);
  }
  const investmentAccounts = new Map(
    [...groups.values()].flatMap(([item]) =>
      item.filename_account ? [[item.filename_account, slotLabel(item)] as const] : [],
    ),
  );
  const investmentPdfs = items.filter((item) => item.kind === "investment_pdf");
  function review(item: BrokerSource, autoPreview?: boolean) {
    if (blocked) return;
    if (item.intake_id !== null) {
      openManualReview(item, autoPreview);
      return;
    }
    const original = originals.current.find((value) => matches(item, value));
    if (!original) {
      setMessages([copy.reselectPdf]);
      uploadInput.current?.focus();
      return;
    }
    setPdf({ file: original.file, key: Date.now() });
  }

  function openManualReview(item: BrokerSource, autoPreview?: boolean) {
    if (item.intake_id === null) {
      const operation = item.operation_issues?.[0];
      setMessages([operation?.reason ?? copy.reselectPdf]);
      return;
    }
    if (technicalDetails.current) technicalDetails.current.open = true;
    onReview(item.intake_id, autoPreview);
    window.requestAnimationFrame(() =>
      document
        .getElementById("month-source-review")
        ?.scrollIntoView?.({ behavior: "smooth", block: "start" }),
    );
  }

  async function acceptFundingFromSource(source: BrokerSource, operation: BrokerSourceOperation) {
    const original = originals.current.find((candidate) => matches(source, candidate));
    if (original) {
      await applyOperation(source, operation, original.file, "external_deposit");
      return;
    }
    setPendingOperation({ source, operation, mode: "external_deposit" });
    setMessages([
      "Выбери тот же XML с прежним именем: после проверки будет записано только это внешнее пополнение.",
    ]);
    requestPendingOperationXml();
  }

  async function linkSourceInstrument(
    source: BrokerSource,
    operation: BrokerSourceOperation,
    instrumentId: number,
  ) {
    if (!operation.security_reg_number || source.intake_id === null || blocked) return;
    const key = `${source.intake_id}:${operation.occurrence.ordinal}`;
    const original = originals.current.find((candidate) => matches(source, candidate));
    setAcceptingOperation(key);
    setMessages([]);
    try {
      const linked = await linkBrokerSourceInstrument(month.id, {
        intake_id: source.intake_id,
        ordinal: operation.occurrence.ordinal,
        reg_number: operation.security_reg_number,
        instrument_id: instrumentId,
      });
      if (linked.reporting_month_id !== month.id) throw new Error(copy.readFailed);
      const refreshed = await readBrokerSources(month.id);
      if (refreshed.reporting_month_id !== month.id) throw new Error(copy.readFailed);
      client.setQueryData(["broker-sources", month.id], refreshed);
      setWorkflow(null);
      await client.invalidateQueries({ queryKey: ["broker-sources", month.id] });
      const currentSource = refreshed.items.find((item) => item.intake_id === source.intake_id);
      const currentOperation = currentSource?.operation_issues?.find(
        (candidate) =>
          candidate.occurrence.import_id === operation.occurrence.import_id &&
          candidate.occurrence.ordinal === operation.occurrence.ordinal,
      );
      if (original) {
        if (!currentSource || currentOperation?.action !== "accept")
          throw new Error("Связка сохранена, но выплата ещё требует проверки перед записью.");
        await applyOperation(
          currentSource,
          currentOperation,
          original.file,
          undefined,
          true,
          instrumentId,
        );
      } else {
        setMessages([
          "Связка бумаги сохранена. Выбери исходный XML, чтобы записать выплату в месяц.",
        ]);
      }
    } catch (error) {
      setMessages([error instanceof Error ? error.message : copy.readFailed]);
    } finally {
      setAcceptingOperation(null);
    }
  }

  function statementState(item: BrokerSource) {
    const receipt = !batches.isError
      ? batches.data?.find((row) => row.accepted.document?.document_sha256 === item.document_sha256)
      : undefined;
    return {
      accepted: receipt !== undefined || item.state === "financial_data_accepted",
      incomplete: receipt?.bookkeeping_ready === false,
    };
  }

  const fileIssues = items.flatMap((item) =>
    (item.review_issues ?? item.exceptions.map((code) => ({ code }))).map((issue, index) => ({
      issue,
      key: `${item.document_sha256}:${index}`,
      label: slotLabel(item),
    })),
  );
  const remarkRows = [
    ...fileIssues.map(({ issue, key, label }) => (
      <Issue key={key} issue={{ ...issue, source_account: label }} />
    )),
    ...readinessRemarks.map((item) => {
      const reason = brokerSourceTitle(item.code);
      // This is the existing account-prefixed broker-readiness message, not a
      // new account resolver or readiness decision. Keep unknown copy intact.
      const account =
        /^(.*): .*\. Проверь подробности в разделе «Месяц → Брокерские выписки»\.$/.exec(
          item.message,
        )?.[1];
      const message =
        account && reason !== UNAVAILABLE_REASON
          ? `${account}: ${reason}`
          : closedFindingCopy(item.message) || reason;
      return (
        <li key={`readiness:${item.code}:${item.message}:${JSON.stringify(item.context)}`}>
          {message}
        </li>
      );
    }),
  ];
  async function declineOperation(
    source: BrokerSource,
    operation: NonNullable<BrokerSource["operation_issues"]>[number],
  ) {
    if (!source.intake_id || decliningOperation) return;
    const ordinal = operation.occurrence.ordinal;
    const key = `${source.intake_id}:${ordinal}`;
    setDecliningOperation(key);
    try {
      const intake = await readSourceIntake(source.intake_id);
      const reference = intake.money_classifications?.find((row) =>
        new RegExp(`^money:${source.intake_id}:money:${ordinal}:[0-9a-f]{64}$`).test(
          row.source_reference,
        ),
      )?.source_reference;
      if (!reference) throw new Error("Операция не найдена в сохранённом источнике.");
      await declineSourceMoneyOperation(source.intake_id, reference);
      const refreshed = await readBrokerSources(month.id);
      if (refreshed.reporting_month_id !== month.id) throw new Error(copy.readFailed);
      client.setQueryData(["broker-sources", month.id], refreshed);
      setWorkflow(null);
      await Promise.all([
        client.invalidateQueries({ queryKey: ["broker-sources", month.id] }),
        client.invalidateQueries({ queryKey: ["source-intakes"] }),
      ]);
    } catch (error) {
      setMessages([error instanceof Error ? error.message : copy.readFailed]);
    } finally {
      setDecliningOperation(null);
    }
  }
  const resultByAccount = new Map<number, NonNullable<typeof workflow>["files"][number]>();
  for (const row of workflow?.files ?? [])
    if (row.accountId !== undefined) resultByAccount.set(row.accountId, row);
  const resultAccounts = [...resultByAccount.values()].sort((a, b) =>
    (a.accountName ?? "").localeCompare(b.accountName ?? "", "ru"),
  );
  const decisionRows: {
    source: BrokerSource;
    operation: NonNullable<BrokerSource["operation_issues"]>[number];
  }[] = [];
  const decisionKeys = new Set<string>();
  for (const source of items) {
    for (const operation of source.operation_issues ?? []) {
      const key = `${source.intake_id}:${operation.occurrence.ordinal}`;
      if (!decisionKeys.has(key)) {
        decisionRows.push({ source, operation });
        decisionKeys.add(key);
      }
    }
  }
  for (const row of workflow?.files ?? []) {
    const source = items.find((item) => item.intake_id === row.intakeId);
    if (!source) continue;
    for (const operation of row.operationIssues ?? []) {
      const key = `${source.intake_id}:${operation.occurrence.ordinal}`;
      if (!decisionKeys.has(key)) {
        decisionRows.push({ source, operation });
        decisionKeys.add(key);
      }
    }
  }
  function workflowFileFor(item: BrokerSource) {
    return workflow?.files.find(
      (file) =>
        (file.intakeId !== undefined &&
          item.intake_id !== null &&
          file.intakeId === item.intake_id) ||
        (!!item.filename && file.name === item.filename),
    );
  }
  function sourceStatus(item: BrokerSource) {
    const workflowRow = workflowFileFor(item);
    if (workflowRow?.status === "unconfirmed") return "Файл сохранён · запись не подтверждена";
    if (item.kind === "investment_pdf") {
      if (item.exceptions.includes("pdf_payout_row_invalid")) return "Нужна проверка данных";
      if (item.proof_state !== "current") return "Сверка устарела";
      if (
        workflowRow?.status === "partial" ||
        ((item.row_count ?? 0) > 0 && (item.accepted_count ?? 0) < (item.row_count ?? 0)) ||
        (item.xml_count != null &&
          item.xml_linked_count != null &&
          item.xml_linked_count < item.xml_count)
      ) {
        return "Нужна проверка данных";
      }
      return "✓ Загружен";
    }
    if (workflowRow?.status === "partial") return "Нужна проверка данных";
    if (item.operation_issues?.length) return "Требует проверки";
    const acceptedReceipt = batches.data?.some(
      (batch) =>
        (batch.status === "draft" || batch.status === "closed") &&
        batch.accepted.document?.document_sha256 === item.document_sha256,
    );
    return item.state === "financial_data_accepted" || acceptedReceipt
      ? "✓ Загружен"
      : "Файл сохранён · данные не подтверждены";
  }
  function needsAccountMapping(item: BrokerSource) {
    return (
      item.kind === "mybroker_xml" &&
      item.intake_id !== null &&
      !accounts.isPending &&
      !accounts.isError &&
      !mappings.isPending &&
      !mappings.isError &&
      !recognizedAccount(item)
    );
  }
  const attentionUploads = (workflow?.files ?? []).filter(
    (file) =>
      file.status === "failed" ||
      ((file.status === "partial" || file.status === "unconfirmed") &&
        !items.some(
          (item) =>
            (file.intakeId !== undefined && item.intake_id === file.intakeId) ||
            item.filename === file.name,
        )),
  );
  function deleteBlockCopy(code: string) {
    const messagesByCode: Record<string, string> = {
      broker_source_receipt_missing:
        "Не найдена запись о принятии выписки; проверь связанные данные перед удалением.",
      broker_source_owner_flow_requires_review:
        "Связанную денежную операцию нужно проверить перед удалением выписки.",
      broker_source_original_missing:
        "Оригинал источника не найден; сначала проверь список файлов.",
      broker_source_multiple_financial_receipts:
        "У выписки несколько принятых финансовых записей; сначала проверь актуальную версию.",
      broker_source_trade_ownership_changed:
        "Сделка связана с другим источником; её нельзя безопасно снять вместе с этим файлом.",
      broker_source_money_ownership_changed:
        "Денежная операция связана с другим источником; проверь её перед удалением.",
    };
    return (
      messagesByCode[code] ?? "Удаление остановлено: сначала проверь связанные финансовые записи."
    );
  }
  const pdfCount = investmentPdfs.reduce((sum, item) => sum + (item.row_count ?? 0), 0);
  const pdfMatched = investmentPdfs.reduce((sum, item) => sum + (item.accepted_count ?? 0), 0);
  const xmlPayoutCount = investmentPdfs.reduce((sum, item) => sum + (item.xml_count ?? 0), 0);
  const xmlLinkedPayoutCount = investmentPdfs.reduce(
    (sum, item) => sum + (item.xml_linked_count ?? 0),
    0,
  );
  const pdfReconciliationAvailable =
    investmentPdfs.length > 0 && investmentPdfs.every((item) => item.accepted_count != null);
  const xmlReconciliationAvailable =
    investmentPdfs.length > 0 &&
    investmentPdfs.every((item) => item.xml_count != null && item.xml_linked_count != null);
  const allXmlPayoutsLinked = xmlReconciliationAvailable && xmlLinkedPayoutCount === xmlPayoutCount;
  const pendingPayoutDecisions = decisionRows.filter(
    ({ operation }) =>
      operation.classification === "coupon" || operation.classification === "dividend",
  ).length;
  const staleDependencies = investmentPdfs.some(
    (item) =>
      item.accepted_count === null ||
      item.exceptions.includes("investment_proof_dependencies_changed"),
  );
  const invalidPdfPayoutRows = investmentPdfs.some((item) =>
    item.exceptions.includes("pdf_payout_row_invalid"),
  );
  const fundingFacts = fundingConfirmation
    ? {
        account:
          accounts.data?.find((account) => account.id === fundingConfirmation.operation.account_id)
            ?.name ??
          recognizedAccount(fundingConfirmation.source)?.name ??
          "Счёт не сопоставлен",
        date: fundingConfirmation.operation.date
          ? formatDate(fundingConfirmation.operation.date)
          : "Дата не указана",
        amount:
          fundingConfirmation.operation.signed_amount === null
            ? "Сумма не определена"
            : formatMoney(fundingConfirmation.operation.signed_amount, {
                currency: fundingConfirmation.operation.currency ?? "валюта не известна",
              }),
        narrative: fundingConfirmation.operation.narrative || "В выписке не указано",
      }
    : null;
  return (
    <div className={workspaceStyles.stack}>
      <section aria-label="Брокерские выписки" className={workspaceStyles.workArea}>
        {month.status !== "closed" && (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className={styles.uploadCompact}
            disabled={blocked}
            onClick={() => {
              setPendingOperation(null);
              uploadInput.current?.click();
            }}
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              const files = Array.from(event.dataTransfer.files);
              if (pendingOperationRef.current ?? pendingOperation) {
                void onSelectedFiles(files);
                return;
              }
              setPendingOperation(null);
              if (!blocked) void choose(files);
            }}
          >
            <span>Загрузить файлы</span>
            <span>или перетащи сюда XML и PDF</span>
          </Button>
        )}
        {month.status !== "closed" && (
          <input
            ref={uploadInput}
            type="file"
            multiple
            accept=".xml,.pdf,application/xml,application/pdf"
            aria-label="Загрузить файлы"
            hidden
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              event.target.value = "";
              void onSelectedFiles(files);
            }}
          />
        )}
        {busy && <p role="status">Проверяем файлы…</p>}
        {pendingOperation && (
          <p ref={pendingOperationPrompt} role="status">
            Ожидается исходный XML для операции.{" "}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                setPendingOperation(null);
                setMessages([]);
              }}
            >
              Отмена
            </Button>
          </p>
        )}
        {[...new Set(messages)].map((message) => (
          <p role="status" key={message}>
            {message}
          </p>
        ))}
        {uncertain && (
          <Button type="button" disabled={busy} onClick={() => void recover()}>
            {copy.recover}
          </Button>
        )}
        {retry && !uncertain && (
          <Button type="button" disabled={blocked} onClick={() => void submit(retry)}>
            {copy.retry}
          </Button>
        )}

        <section aria-label="Файлы месяца">
          <h4>Файлы</h4>
          <div className={styles.tableScroll}>
            <table className={styles.fileTable}>
              <thead>
                <tr>
                  <th scope="col">Файл</th>
                  <th scope="col">Статус</th>
                  <th scope="col" aria-label="Действия" />
                </tr>
              </thead>
              <tbody>
                {query.isPending ? (
                  <tr>
                    <td colSpan={3}>Загружаем файлы…</td>
                  </tr>
                ) : query.isError ? (
                  <tr>
                    <td colSpan={3}>{copy.readFailed}</td>
                  </tr>
                ) : items.length ? (
                  items.map((item) => {
                    const workflowRow = workflowFileFor(item);
                    const statusLabel = sourceStatus(item);
                    return (
                      <tr key={`${item.kind}:${item.document_sha256}`}>
                        <td className={styles.filenameCell}>
                          {item.filename?.trim() || slotLabel(item)}
                        </td>
                        <td>
                          <span
                            className={
                              statusLabel === "✓ Загружен" ? styles.loaded : styles.needsReview
                            }
                          >
                            {statusLabel}
                          </span>
                          {(workflowRow?.status === "unconfirmed" ||
                            workflowRow?.status === "partial") &&
                            workflowRow.summary && (
                              <small className={styles.deleteReason}>{workflowRow.summary}</small>
                            )}
                          {needsAccountMapping(item) && (
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              disabled={blocked || reviewDisabled}
                              onClick={() => review(item)}
                            >
                              Сопоставить счёт
                            </Button>
                          )}
                          {item.kind === "mybroker_xml" && item.deletable === false && (
                            <small className={styles.deleteReason}>
                              {deleteBlockCopy(item.delete_block_reason ?? "")}
                            </small>
                          )}
                        </td>
                        <td className={styles.actionCell}>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className={styles.deleteButton}
                            aria-label="Удалить файл"
                            disabled={
                              blocked ||
                              deletingProof ||
                              month.status !== "draft" ||
                              (item.kind === "mybroker_xml" && item.deletable === false)
                            }
                            onClick={() => setDeleteFile(item)}
                          >
                            <svg aria-hidden="true" viewBox="0 0 20 20" width="16" height="16">
                              <path
                                d="M4 6h12m-10 0 .6 10h6.8L14 6M8 6V4h4v2m-3 3v4m2-4v4"
                                fill="none"
                                stroke="currentColor"
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                strokeWidth="1.5"
                              />
                            </svg>
                          </Button>
                        </td>
                      </tr>
                    );
                  })
                ) : null}
                {attentionUploads.map((file) => (
                  <tr key={`${file.status}:${file.name}`}>
                    <td className={styles.filenameCell}>{file.name}</td>
                    <td>
                      <span
                        className={file.status === "failed" ? styles.failed : styles.needsReview}
                      >
                        {file.status === "failed"
                          ? "Ошибка"
                          : file.status === "unconfirmed"
                            ? "Не подтверждён"
                            : "Частично"}
                      </span>
                      <small className={styles.deleteReason}>{file.summary}</small>
                    </td>
                    <td className={styles.actionCell} />
                  </tr>
                ))}
                {!query.isPending &&
                  !query.isError &&
                  !items.length &&
                  !attentionUploads.length && (
                    <tr>
                      <td colSpan={3}>Для месяца ещё нет файлов.</td>
                    </tr>
                  )}
              </tbody>
            </table>
          </div>
        </section>

        <section aria-label="Результат">
          <h4>Результат</h4>
          {resultAccounts.length ? (
            <div className={styles.tableScroll}>
              <table className={styles.resultTable}>
                <thead>
                  <tr>
                    <th scope="col">Данные</th>
                    {resultAccounts.map((account) => (
                      <th scope="col" key={account.accountId}>
                        {account.accountName}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <th scope="row">Позиций</th>
                    {resultAccounts.map((account) => (
                      <td key={account.accountId}>{account.positions ?? 0}</td>
                    ))}
                  </tr>
                  <tr>
                    <th scope="row">Сделок</th>
                    {resultAccounts.map((account) => (
                      <td key={account.accountId}>{account.trades ?? 0}</td>
                    ))}
                  </tr>
                  <tr>
                    <th scope="row">Остаток</th>
                    {resultAccounts.map((account) => (
                      <td key={account.accountId}>
                        {account.endingCash == null
                          ? "Не подтверждён"
                          : formatMoney(account.endingCash, { currency: "RUB" })}
                      </td>
                    ))}
                  </tr>
                  <tr>
                    <th scope="row">Выплаты</th>
                    {resultAccounts.map((account) => (
                      <td
                        key={account.accountId}
                        className={
                          account.payouts === "Требует проверки" ? styles.needsReview : undefined
                        }
                      >
                        {account.payouts ?? "0"}
                      </td>
                    ))}
                  </tr>
                </tbody>
              </table>
            </div>
          ) : (
            <p>После обработки здесь появятся позиции, сделки, остатки и выплаты.</p>
          )}
        </section>

        {investmentPdfs.length > 0 && (
          <section aria-label="Сверка выплат">
            <h4>Сверка выплат</h4>
            <p
              className={
                !staleDependencies &&
                !invalidPdfPayoutRows &&
                pdfReconciliationAvailable &&
                allXmlPayoutsLinked &&
                pdfCount > 0 &&
                pdfMatched === pdfCount &&
                pendingPayoutDecisions === 0
                  ? styles.loaded
                  : undefined
              }
            >
              {invalidPdfPayoutRows
                ? "Сверка неполная: в инвестиционном PDF есть неразборчивые строки выплат."
                : staleDependencies
                  ? "Сверка PDF устарела после изменения источников — после завершения разбора загрузи инвестиционный PDF повторно."
                  : pdfReconciliationAvailable
                    ? pdfCount === 0
                      ? "Выплат для сверки в PDF не найдено"
                      : pdfMatched === pdfCount && pendingPayoutDecisions > 0
                        ? `По PDF-отчёту: ${pdfCount} выплат · ещё ждут решения ниже: ${pendingPayoutDecisions}`
                        : pdfMatched < pdfCount
                          ? `${pdfMatched} из ${pdfCount} совпали · ${pdfCount - pdfMatched} требуют сверки`
                          : allXmlPayoutsLinked
                            ? `✓ ${pdfMatched} из ${pdfCount} совпали`
                            : xmlReconciliationAvailable
                              ? `PDF: ${pdfMatched} из ${pdfCount} строк · XML: ${xmlLinkedPayoutCount} из ${xmlPayoutCount} выплат связаны`
                              : "Сверка PDF ещё не подтверждена"
                    : "Сверка PDF ещё не подтверждена"}
            </p>
          </section>
        )}

        {decisionRows.length > 0 && (
          <section aria-label="Требуется решение">
            <h4>Требуется решение</h4>
            <ul className={styles.decisionList}>
              {decisionRows.map(({ source, operation }) => {
                const accountName =
                  (operation.account_id === null
                    ? null
                    : accounts.data?.find((account) => account.id === operation.account_id)
                        ?.name) ??
                  recognizedAccount(source)?.name ??
                  "Счёт не сопоставлен";
                const actionLabel =
                  operation.action === "account"
                    ? "Сопоставить счёт"
                    : operation.action === "instrument"
                      ? "Сопоставить бумагу"
                      : operation.classification === "external_deposit"
                        ? "Сопоставить источник пополнения"
                        : "Разобрать вручную";
                const operationKey = `${source.intake_id}:${operation.occurrence.ordinal}`;
                return (
                  <li key={operationKey}>
                    <div>
                      <strong>{operation.description || "Денежная операция"}</strong>
                      <span> · {accountName}</span>
                      {operation.date && <span> · {formatDate(operation.date)}</span>}
                      <span>
                        {" "}
                        ·{" "}
                        {operation.signed_amount === null
                          ? "сумма не определена"
                          : formatMoney(operation.signed_amount, {
                              currency: operation.currency ?? "валюта неизвестна",
                            })}
                      </span>
                    </div>
                    {operation.narrative && (
                      <p className={styles.narrative}>Из выписки: {operation.narrative}</p>
                    )}
                    <p>{operation.reason}</p>
                    <div className={styles.decisionActions}>
                      {operation.action === "accept" ? (
                        <Button
                          type="button"
                          variant="primary"
                          size="sm"
                          disabled={blocked || acceptingOperation !== null}
                          onClick={() => void acceptFromSource(source, operation)}
                        >
                          {acceptingOperation === operationKey
                            ? "Записываем…"
                            : "Записать из выписки"}
                        </Button>
                      ) : operation.action === "instrument" && operation.security_reg_number ? (
                        <InlineInstrumentLink
                          monthId={month.id}
                          operation={operation}
                          busy={blocked || acceptingOperation !== null || month.status !== "draft"}
                          hasOriginal={originals.current.some((candidate) =>
                            matches(source, candidate),
                          )}
                          onLink={(instrumentId) =>
                            void linkSourceInstrument(source, operation, instrumentId)
                          }
                        />
                      ) : operation.action === "review" &&
                        operation.classification === "external_deposit" ? (
                        <>
                          <Button
                            type="button"
                            variant="primary"
                            size="sm"
                            disabled={blocked || month.status !== "draft"}
                            onClick={() => void acceptFundingFromSource(source, operation)}
                          >
                            {acceptingOperation === operationKey
                              ? "Записываем…"
                              : "Записать как внешнее пополнение"}
                          </Button>
                          <Button
                            type="button"
                            variant="secondary"
                            size="sm"
                            disabled={blocked || reviewDisabled}
                            onClick={() => openManualReview(source, true)}
                          >
                            Разобрать вручную
                          </Button>
                        </>
                      ) : (
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          disabled={blocked || reviewDisabled}
                          onClick={() => void acceptFromSource(source, operation)}
                        >
                          {actionLabel}
                        </Button>
                      )}
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        disabled={
                          blocked ||
                          acceptingOperation !== null ||
                          decliningOperation !== null ||
                          month.status !== "draft"
                        }
                        onClick={() => void declineOperation(source, operation)}
                      >
                        Не принимать
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>
        )}

        <ConfirmDialog
          open={fundingConfirmation !== null}
          title="Подтвердить внешнее пополнение?"
          description="Подтверди, что перевод пришёл с твоего собственного внешнего счёта за пределами Hermes. Это не должен быть перевод между твоими счетами в Hermes, выплата или возврат."
          confirmLabel="Подтвердить и записать"
          busy={confirmingFunding}
          onCancel={() => {
            if (!confirmingFunding) {
              if (fundingConfirmation)
                clearFundingAttempt(
                  month.id,
                  fundingConfirmation.source,
                  fundingConfirmation.operation,
                );
              setFundingConfirmation(null);
              setFundingAttestation({
                externalSourceConfirmed: false,
                debitAccountConfirmed: false,
                postingDateConfirmed: false,
                amountDirectionConfirmed: false,
              });
              setMessages([]);
            }
          }}
          confirmDisabled={
            month.status !== "draft" ||
            !fundingAttestation.externalSourceConfirmed ||
            !fundingAttestation.debitAccountConfirmed ||
            !fundingAttestation.postingDateConfirmed ||
            !fundingAttestation.amountDirectionConfirmed
          }
          onConfirm={() => void confirmExternalFunding()}
        >
          {fundingFacts && (
            <dl className={styles.fundingFacts}>
              <div>
                <dt>Дата</dt>
                <dd>{fundingFacts.date}</dd>
              </div>
              <div>
                <dt>Счёт</dt>
                <dd>{fundingFacts.account}</dd>
              </div>
              <div>
                <dt>Сумма</dt>
                <dd>{fundingFacts.amount}</dd>
              </div>
              <div>
                <dt>Из выписки</dt>
                <dd>{fundingFacts.narrative}</dd>
              </div>
            </dl>
          )}
          <div className={styles.fundingAttestations}>
            <label>
              <input
                type="checkbox"
                checked={fundingAttestation.externalSourceConfirmed}
                onChange={(event) =>
                  setFundingAttestation((current) => ({
                    ...current,
                    externalSourceConfirmed: event.target.checked,
                  }))
                }
              />
              Подтверждаю, что источник средств находится вне Hermes, это не внутренний перевод,
              выплата или возврат.
            </label>
            <label>
              <input
                type="checkbox"
                checked={fundingAttestation.debitAccountConfirmed}
                onChange={(event) =>
                  setFundingAttestation((current) => ({
                    ...current,
                    debitAccountConfirmed: event.target.checked,
                  }))
                }
              />
              Проверяю по банковской выписке точный счёт списания: это мой счёт вне Hermes, а не
              учтённый здесь счёт.
            </label>
            <label>
              <input
                type="checkbox"
                checked={fundingAttestation.postingDateConfirmed}
                onChange={(event) =>
                  setFundingAttestation((current) => ({
                    ...current,
                    postingDateConfirmed: event.target.checked,
                  }))
                }
              />
              Подтверждаю, что дата зачисления совпадает с датой в выписке.
            </label>
            <label>
              <input
                type="checkbox"
                checked={fundingAttestation.amountDirectionConfirmed}
                onChange={(event) =>
                  setFundingAttestation((current) => ({
                    ...current,
                    amountDirectionConfirmed: event.target.checked,
                  }))
                }
              />
              Подтверждаю сумму и направление зачисления по выписке.
            </label>
          </div>
          {messages.length > 0 && <p role="alert">{messages.join(" ")}</p>}
        </ConfirmDialog>
        <ConfirmDialog
          open={deleteFile !== null}
          title="Удалить сохранённый файл?"
          description={
            deleteFile?.kind === "mybroker_xml"
              ? "Будут сняты только неизменённые факты, принадлежащие исключительно этой выписке. Ручные и разделяемые позиции, остатки и операции останутся на месте."
              : deleteFile?.kind === "income_pdf"
                ? "Сверка PDF будет снята. Удалятся только выплаты, созданные исключительно этим отчётом; существующие выплаты, которые он подтверждает, останутся."
                : "Будет снята только сверка этого PDF. Денежные записи, позиции и сделки не изменятся."
          }
          confirmLabel="Удалить файл"
          danger
          busy={deletingProof}
          onCancel={() => setDeleteFile(null)}
          onConfirm={() => {
            if (!deleteFile || deletingProof) return;
            setDeletingProof(true);
            void deleteBrokerSourceFile(month.id, deleteFile)
              .then(async (result) => {
                if ((result.retired_proofs ?? result.retired_files ?? 0) < 1)
                  throw new Error("Удаление файла не подтверждено.");
                client.removeQueries({ queryKey: ["source-intakes"] });
                await Promise.all([
                  client.invalidateQueries({ queryKey: ["broker-sources", month.id] }),
                  client.invalidateQueries({ queryKey: ["broker-months", month.id] }),
                  client.invalidateQueries({ queryKey: ["cash-balances"] }),
                  client.invalidateQueries({ queryKey: ["investment-flows"] }),
                  client.invalidateQueries({ queryKey: ["source-returns"] }),
                  client.invalidateQueries({ queryKey: ["returns"] }),
                ]);
                setDeleteFile(null);
                setWorkflow(null);
              })
              .catch((error) =>
                setMessages([
                  error instanceof Error ? error.message : "Не удалось безопасно удалить файл.",
                ]),
              )
              .finally(() => setDeletingProof(false));
          }}
        />

        <details ref={technicalDetails}>
          <summary>Технические подробности</summary>
          <div className={styles.technicalDetails}>
            {groups.size > 0 && (
              <section aria-label="Ручной разбор XML">
                <h4>Ручной разбор XML</h4>
                {[...groups.entries()].map(([key, versions]) => {
                  const latest = versions[0];
                  const state = statementState(latest);
                  return (
                    <div className={styles.reviewRow} key={key}>
                      <strong>{slotLabel(latest)}</strong>
                      <span>{state.accepted ? "Данные выписки приняты" : "Данные не приняты"}</span>
                      {state.incomplete && <span>Некоторые операции требуют разбора</span>}
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        disabled={blocked || reviewDisabled}
                        onClick={() => review(latest, !state.accepted)}
                      >
                        {month.status === "closed" || (state.accepted && !state.incomplete)
                          ? "Посмотреть выписку"
                          : state.incomplete
                            ? "Разобрать операции"
                            : "Проверить и принять"}
                      </Button>
                    </div>
                  );
                })}
              </section>
            )}
            {monthReview}
            {items.some(
              (item) => item.kind === "income_pdf" && item.state !== "financial_data_accepted",
            ) && (
              <section aria-label="Ручная сверка депозитарного PDF">
                <h4>Ручная сверка депозитарного PDF</h4>
                {items
                  .filter(
                    (item) =>
                      item.kind === "income_pdf" && item.state !== "financial_data_accepted",
                  )
                  .map((item) => (
                    <div className={styles.reviewRow} key={item.document_sha256}>
                      <strong>{item.filename || slotLabel(item)}</strong>
                      <Button
                        type="button"
                        size="sm"
                        disabled={blocked || reviewDisabled}
                        onClick={() => review(item)}
                      >
                        Проверить выплаты
                      </Button>
                    </div>
                  ))}
              </section>
            )}
            {investmentFiles.length > 0 &&
              investmentFiles.map(({ file, document_sha256 }) => (
                <div className={styles.reviewRow} key={document_sha256}>
                  <strong>{file.name}</strong>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={blocked}
                    onClick={() => {
                      setInvestmentPdf(file);
                      investmentStep.current?.focus();
                    }}
                  >
                    Перейти к сверке
                  </Button>
                </div>
              ))}
            {!!step?.attention_count && <p role="status">Есть замечания: {step.attention_count}</p>}
            {remarkRows.length > 0 && (
              <section aria-label="Замечания к выпискам">
                <h4>Замечания к выпискам</h4>
                <ul>{remarkRows}</ul>
              </section>
            )}
            <section
              aria-label="Сверка выплат с инвестиционным PDF"
              ref={investmentStep}
              tabIndex={-1}
              className={workspaceStyles.workArea}
            >
              <h4>Сверка выплат с инвестиционным PDF</h4>
              {month.status !== "closed" && (
                <fieldset
                  className={styles.proofForm}
                  disabled={busy || applying || disabled || !!pdf || !!uncertain}
                >
                  <SourceReportPreviewPanel
                    monthPdf={investmentPdf}
                    xmlFiles={reportXmlFiles ?? xmlFiles}
                    onPendingChange={setProofPending}
                    onSaved={() => {
                      void client.invalidateQueries({ queryKey: ["source-returns"] });
                      void client.invalidateQueries({ queryKey: ["returns"] });
                      void client.invalidateQueries({ queryKey: ["broker-sources", month.id] });
                    }}
                  />
                </fieldset>
              )}
              <SavedInvestmentReports
                monthAccounts={investmentAccounts}
                period={`${String(month.year)}-${String(month.month).padStart(2, "0")}`}
              />
            </section>
            {pdf && (
              <section className={workspaceStyles.workArea}>
                <h4>{copy.pdfReview}</h4>
                <Button type="button" disabled={applying} onClick={() => setFinishPdf(true)}>
                  {copy.finishReview}
                </Button>
                {accounts.isPending || instruments.isPending ? (
                  <p>{copy.loading}</p>
                ) : accounts.isError || instruments.isError ? (
                  <p role="status">{copy.readFailed}</p>
                ) : (
                  <StatementImportPanel
                    key={pdf.key}
                    initialFile={pdf.file}
                    accounts={accounts.data ?? []}
                    instruments={instruments.data ?? []}
                    readOnly={month.status === "closed"}
                    targetPeriod={{ year: month.year, month: month.month }}
                    onApplyingChange={setApplying}
                    verifyApplied={(verification) => confirmStatementApply(month.id, verification)}
                    onApplied={async () => {
                      await client.invalidateQueries({ queryKey: ["broker-sources", month.id] });
                    }}
                  />
                )}
              </section>
            )}
            {children}
          </div>
        </details>
        <ConfirmDialog
          open={finishPdf}
          title={copy.finishReview}
          description={copy.discardPdf}
          confirmLabel={copy.finishReview}
          cancelLabel={copy.stay}
          onCancel={() => setFinishPdf(false)}
          onConfirm={() => {
            setPdf(null);
            setFinishPdf(false);
          }}
        />
      </section>
    </div>
  );
}
