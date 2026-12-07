import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { listAccounts } from "../../api/accounts";
import { listBrokerIdentityMappings } from "../../api/brokerIdentityMappings";
import {
  type BrokerWorkflowResult,
  processBrokerMonthlyFiles,
} from "../../api/brokerMonthlyWorkflow";
import {
  type BrokerSource,
  type BrokerSourceIssue,
  type BrokerSources,
  brokerFileIdentity,
  declineSourceMoneyOperation,
  deleteBrokerSourceFile,
  readBrokerSources,
  uploadBrokerSources,
} from "../../api/brokerSources";
import { listCashBalances } from "../../api/cash";
import { listInstruments } from "../../api/instruments";
import { listInvestmentFlows } from "../../api/investmentFlows";
import type { MonthChecklistStep } from "../../api/monthCloseWorkflow";
import { readSourceIntake, type SourceIntake } from "../../api/sourceIntake";
import type { CloseReadinessItem, ReportingMonth } from "../../api/types";
import { formatDate, formatMoney, pluralRu } from "../../lib/format";
import { brokerSourceTitle } from "../../lib/ownerCopy";
import { UNAVAILABLE_REASON } from "../../lib/reasonCopy";
import { MonthPanelTotal } from "../../ui-v2/MonthPanelTotal";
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
  const [pdf, setPdf] = useState<{ file: File; key: number } | null>(null);
  const [investmentFiles, setInvestmentFiles] = useState<Original[]>([]);
  const [investmentPdf, setInvestmentPdf] = useState<File | null>(null);
  const investmentStep = useRef<HTMLElement>(null);
  const uploadInput = useRef<HTMLInputElement>(null);
  const originals = useRef<Original[]>([]);
  const query = useQuery({
    queryKey: ["broker-sources", month.id],
    queryFn: async ({ signal }) => {
      const result = await readBrokerSources(month.id, signal);
      if (result.reporting_month_id !== month.id || !Array.isArray(result.items))
        throw new Error(copy.readFailed);
      return result;
    },
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  const accounts = useQuery({
    queryKey: ["broker-source-pdf-accounts", month.id],
    queryFn: ({ signal }) => listAccounts(signal),
    enabled: true,
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  const mappings = useQuery({
    queryKey: ["broker-identity-mappings", "alfa_mybroker"],
    queryFn: ({ signal }) => listBrokerIdentityMappings("alfa_mybroker", signal),
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  const batches = useQuery({
    ...brokerMonthQuery(month.id),
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  const instruments = useQuery({
    queryKey: ["broker-source-pdf-instruments", month.id],
    queryFn: ({ signal }) => listInstruments({ active: true }, signal),
    enabled: pdf !== null,
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    onPendingChange?.(busy || applying || proofPending || uncertain !== null);
    return () => onPendingChange?.(false);
  }, [busy, applying, proofPending, uncertain, onPendingChange]);
  useEffect(() => {
    onDirtyChange?.(pdf !== null);
    return () => onDirtyChange?.(false);
  }, [pdf, onDirtyChange]);

  // The one-result summary is rebuilt from authoritative saved reads after a
  // page reload. It never turns a stored source or stale proof into a write.
  useEffect(() => {
    if (
      workflow ||
      query.isPending ||
      batches.isPending ||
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
        const aliases = [...new Set([item.filename_account, ...item.source_accounts])].filter(
          Boolean,
        );
        const bindings = aliases.map((alias) => {
          const matches = mappings.data.filter(
            (mapping) =>
              mapping.subject_kind === "account" &&
              mapping.status === "effective" &&
              mapping.provider_identity === alias,
          );
          return matches.length === 1 ? matches[0].hermes_target_id : null;
        });
        const mappedId = bindings.every((id) => id !== null && id === bindings[0])
          ? bindings[0]
          : null;
        const accountId =
          (item.intake_id === null ? null : accountByIntake?.[item.intake_id]) ?? mappedId;
        const account = accounts.data.find((candidate) => candidate.id === accountId);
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
            status: "partial",
            summary: "Оригинал сохранён; финансовая запись для этой версии не подтверждена.",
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
          payouts = `${flows.filter((flow) => flow.source_import_id === receipt.import_id && (flow.flow_type === "coupon" || flow.flow_type === "dividend")).length} записано`;
        } catch {
          // Keep only the values confirmed by the exact saved receipt.
        }
        const account = accounts.data.find((row) => row.id === receipt.account_id);
        const declinedOperations =
          item.money_decisions?.filter(
            (choice) => choice.classification === "unknown" && choice.status === "confirmed",
          ).length ?? 0;
        files.push({
          name: item.filename || "XML-выписка",
          intakeId: item.intake_id ?? undefined,
          status: receipt.bookkeeping_ready ? "processed" : "partial",
          summary: `Счёт «${account?.name ?? "определённый счёт"}»: позиции ${receipt.accepted.position_ids.length}; остаток ${endingCash == null ? "не подтверждён" : `${endingCash} ₽`}; сделки ${receipt.accepted.trade_ids.length}; выплаты ${payouts}${declinedOperations ? `; отклонено операций: ${declinedOperations}` : ""}.`,
          ...(item.review_issues?.length ? { issues: item.review_issues } : {}),
        });
      }
      if (reports.length) {
        const count = reports.reduce((total, item) => total + (item.row_count ?? 0), 0);
        const linked = reports.reduce((total, item) => total + (item.accepted_count ?? 0), 0);
        const stale = reports.some((item) => item.proof_state === "stale");
        files.push({
          name:
            reports.length === 1
              ? reports[0].filename || "Инвестиционный PDF"
              : "Инвестиционные PDF",
          status: stale || linked !== count ? "partial" : "processed",
          summary: stale
            ? `Сверка PDF устарела после изменения источника; текущее число связей не подтверждено (${count} строк в отчётах).`
            : `Сверка выплат по ${reports.length} PDF: ${linked}/${count} связей подтверждено. Это сверка, не денежная запись.`,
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
    query.data,
    batches.isPending,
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
        setWorkflow(processed);
        // BrokerMonth/Money/proof writes happen after the initial upload GET.
        // Refresh the persisted file list only after those writers finish so a
        // newly current PDF proof does not remain displayed as stale in cache.
        await client.invalidateQueries({ queryKey: ["broker-sources", month.id] });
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
  const blocked = disabled || busy || applying || proofPending || !!uncertain || !!pdf;
  function recognizedAccount(item: BrokerSource) {
    const aliases = [...new Set([item.filename_account, ...item.source_accounts])].filter(Boolean);
    const bindings = aliases.map((alias) => {
      const matches = mappings.data?.filter(
        (mapping) =>
          mapping.subject_kind === "account" &&
          mapping.status === "effective" &&
          mapping.provider_identity === alias,
      );
      return matches?.length === 1 ? matches[0].hermes_target_id : null;
    });
    const accountId = bindings.every((id) => id !== null && id === bindings[0])
      ? bindings[0]
      : null;
    const storedId = item.intake_id === null ? null : accountByIntake?.[item.intake_id];
    return accounts.data?.find((a) => a.id === (storedId ?? accountId));
  }
  const slotLabel = (item: BrokerSource) =>
    item.kind === "income_pdf"
      ? copy.pdfSlot
      : (recognizedAccount(item)?.name ?? (item.source_accounts.join(" / ") || "Счёт из выписки"));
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
  const incomePdfs = items.filter((item) => item.kind === "income_pdf");
  const currentIncomePdfs = [
    ...new Map(
      [...incomePdfs]
        .sort((a, b) => (b.receipt_seq ?? 0) - (a.receipt_seq ?? 0))
        .map((item) => [item.slot, item] as const),
    ).values(),
  ];
  const investmentPdfs = items.filter((item) => item.kind === "investment_pdf");
  const currentFiles = [
    ...[...groups.values()].map(([item]) => item),
    ...currentIncomePdfs,
    ...investmentPdfs,
  ].sort(
    (a, b) => a.kind.localeCompare(b.kind) || a.document_sha256.localeCompare(b.document_sha256),
  );
  const fileCount = currentFiles.length;
  function reportAccountLabel(item: BrokerSource) {
    const names = [...new Set(item.source_accounts)].map((alias) => {
      const matches = mappings.data?.filter(
        (mapping) =>
          mapping.subject_kind === "account" &&
          mapping.status === "effective" &&
          mapping.provider_identity === alias,
      );
      return matches?.length === 1
        ? (accounts.data?.find((account) => account.id === matches[0].hermes_target_id)?.name ??
            null)
        : null;
    });
    return names.length && names.every(Boolean)
      ? [...new Set(names)].join(" / ")
      : "счета не сопоставлены";
  }
  function review(item: BrokerSource, autoPreview?: boolean) {
    if (blocked) return;
    if (item.intake_id !== null) {
      onReview(item.intake_id, autoPreview);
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

  function statementState(item: BrokerSource) {
    const receipt = !batches.isError
      ? batches.data?.find((row) => row.accepted.document?.document_sha256 === item.document_sha256)
      : undefined;
    return {
      accepted: receipt !== undefined || item.state === "financial_data_accepted",
      incomplete: receipt?.bookkeeping_ready === false,
    };
  }

  function statementAction(
    item: BrokerSource,
    { accepted, incomplete }: ReturnType<typeof statementState>,
  ) {
    return (
      <>
        <div>
          <span>{accepted ? "Принято в месяц" : "Не принято в месяц"}</span>
          {incomplete && <small className={styles.contractNumber}>Нужен разбор операций</small>}
        </div>
        <Button
          type="button"
          variant="secondary"
          disabled={blocked || reviewDisabled}
          onClick={() => review(item, !accepted)}
        >
          {month.status === "closed" || (accepted && !incomplete)
            ? "Посмотреть выписку"
            : incomplete
              ? "Разобрать операции"
              : "Проверить и принять"}
        </Button>
      </>
    );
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
  async function declineOperation(item: BrokerWorkflowResult["files"][number], ordinal: number) {
    if (!item.intakeId || decliningOperation) return;
    const key = `${item.intakeId}:${ordinal}`;
    setDecliningOperation(key);
    try {
      const intake = await readSourceIntake(item.intakeId);
      const reference = intake.money_classifications?.find((row) =>
        new RegExp(`^money:${item.intakeId}:money:${ordinal}:[0-9a-f]{64}$`).test(
          row.source_reference,
        ),
      )?.source_reference;
      if (!reference) throw new Error("Операция не найдена в сохранённом источнике.");
      await declineSourceMoneyOperation(item.intakeId, reference);
      setWorkflow((current) =>
        current
          ? {
              ...current,
              files: current.files.map((file) =>
                file === item
                  ? {
                      ...file,
                      operationIssues: file.operationIssues?.map((operation) =>
                        operation.occurrence.ordinal === ordinal
                          ? { ...operation, declined: true }
                          : operation,
                      ),
                    }
                  : file,
              ),
            }
          : current,
      );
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
  return (
    <div className={workspaceStyles.stack}>
      {!workflow && (
        <MonthPanelTotal
          value={
            query.isSuccess
              ? `${groups.size} ${pluralRu(groups.size, ["счёт", "счёта", "счетов"])} · ${fileCount} ${pluralRu(fileCount, ["файл", "файла", "файлов"])}`
              : "—"
          }
        />
      )}
      <section aria-labelledby="broker-upload-heading" className={workspaceStyles.workArea}>
        <h3 id="broker-upload-heading">Брокерские выписки</h3>
        {month.status !== "closed" && (
          <fieldset
            disabled={blocked}
            className={styles.upload}
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              if (!blocked) void choose(Array.from(event.dataTransfer.files));
            }}
          >
            <legend>Перетащи сюда XML и PDF</legend>
            <label>
              {copy.choose}
              <input
                ref={uploadInput}
                type="file"
                multiple
                accept=".xml,.pdf,application/xml,application/pdf"
                aria-label={copy.choose}
                onChange={(event) => {
                  const files = Array.from(event.target.files ?? []);
                  event.target.value = "";
                  void choose(files);
                }}
              />
            </label>
            <p>Подойдут XML-выписки, депозитарный отчёт о выплатах и инвестиционный отчёт Альфы.</p>
          </fieldset>
        )}
        {busy && <p role="status">Проверяем файлы…</p>}
        {[...new Set(messages)].map((message) => (
          <p role="status" key={message}>
            {message}
          </p>
        ))}
        {workflow && (
          <section aria-label="Итог обработки выписок" className={styles.workflowResult}>
            <h4>{workflow.title}</h4>
            <p role="status">{workflow.summary}</p>
            <ul>
              {workflow.files.map((item, index) => {
                const details = [...new Set(item.details ?? [])].filter(
                  (detail) =>
                    !["5_UFSR_unsupported", "unparsed_source_rows", "pending_not_cash"].includes(
                      detail,
                    ),
                );
                const issues = item.issues ?? [];
                const operations = item.operationIssues ?? [];
                return (
                  // biome-ignore lint/suspicious/noArrayIndexKey: File batch order is the upload request identity.
                  <li key={`${index}:${item.name}`}>
                    <strong>{item.name}</strong>
                    <p>{item.summary}</p>
                    {item.unconfirmed && (
                      <small>
                        {/не подтвержд/i.test(item.summary)
                          ? "Повтори загрузку этих файлов, чтобы сверить результат без повтора записи."
                          : `Не подтверждено: ${item.unconfirmed}. Повтори загрузку этих файлов, чтобы сверить результат без повтора записи.`}
                      </small>
                    )}
                    {(issues.length > 0 || operations.length > 0 || details.length > 0) && (
                      <details>
                        <summary>
                          {operations.length
                            ? `Спорные денежные операции · ${operations.length}`
                            : issues.length
                              ? `Операции без решения · ${issues.length}`
                              : `Проверить сведения · ${details.length}`}
                        </summary>
                        <ul>
                          {operations.length > 0
                            ? operations.map((operation) => (
                                <li
                                  key={`${operation.occurrence.import_id}:${operation.occurrence.ordinal}`}
                                >
                                  <p>
                                    {operation.description || "Денежная операция"} ·{" "}
                                    {formatDate(operation.date)} ·{" "}
                                    {formatMoney(operation.signed_amount, {
                                      currency: operation.currency,
                                    })}
                                  </p>
                                  <p>
                                    {[
                                      ...new Set(
                                        operation.reasons.map((reason) => {
                                          const copy = brokerSourceTitle(reason);
                                          return copy === UNAVAILABLE_REASON
                                            ? "Строку нельзя однозначно провести по сохранённым доказательствам."
                                            : copy;
                                        }),
                                      ),
                                    ].join(" ")}
                                  </p>
                                  {operation.declined ? (
                                    <small>Не записана по твоему решению.</small>
                                  ) : item.intakeId ? (
                                    <div className={workspaceStyles.stack}>
                                      <Button
                                        type="button"
                                        variant="secondary"
                                        onClick={() => onReview(item.intakeId as number, true)}
                                      >
                                        Принять из выписки
                                      </Button>
                                      <Button
                                        type="button"
                                        variant="secondary"
                                        disabled={decliningOperation !== null}
                                        onClick={() =>
                                          void declineOperation(item, operation.occurrence.ordinal)
                                        }
                                      >
                                        Не принимать
                                      </Button>
                                    </div>
                                  ) : null}
                                </li>
                              ))
                            : issues.length > 0
                              ? issues.map((issue, issueIndex) => (
                                  <Issue
                                    key={`${issue.code}:${issue.ordinal ?? issueIndex}`}
                                    issue={issue}
                                    onResolve={
                                      item.intakeId
                                        ? () => onReview(item.intakeId as number, true)
                                        : undefined
                                    }
                                  />
                                ))
                              : details.map((detail) => {
                                  const copy = brokerSourceTitle(detail);
                                  const message =
                                    copy === UNAVAILABLE_REASON
                                      ? "Отдельную операцию не удалось однозначно обработать. Проверь её в существующем разделе «Выплаты» или «Счета и позиции»."
                                      : copy;
                                  return <li key={detail}>{message}</li>;
                                })}
                        </ul>
                      </details>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        )}
        <section aria-label="Текущие файлы месяца">
          <h4>Текущие файлы месяца</h4>
          {query.isPending ? (
            <p role="status">Загружаем список файлов…</p>
          ) : query.isError ? (
            <p role="status">{copy.readFailed}</p>
          ) : currentFiles.length ? (
            <ul aria-label="Текущие файлы месяца">
              {currentFiles.map((item) => (
                <li key={`${item.kind}:${item.document_sha256}`}>
                  <strong>{item.filename || slotLabel(item)}</strong>
                  <span>
                    {item.kind === "investment_pdf"
                      ? `Инвестиционный отчёт · ${reportAccountLabel(item)} · ${formatDate(item.covered_from)} — ${formatDate(item.covered_to)} · сверка ${item.accepted_count == null ? "не подтверждена" : `${item.accepted_count}/${item.row_count ?? 0}`} · ${item.proof_state === "stale" ? "устарела" : "сохранена"}`
                      : `${slotLabel(item)} · ${formatDate(item.covered_from)} — ${formatDate(item.covered_to)} · ${
                          (item.kind === "mybroker_xml" && statementState(item).accepted) ||
                          item.state === "financial_data_accepted"
                            ? "Финансовая запись подтверждена"
                            : item.state === "needs_decision"
                              ? "Требуется решение по данным"
                              : "Исходник сохранён"
                        }${item.money_decisions?.filter((choice) => choice.classification === "unknown" && choice.status === "confirmed").length ? ` · отклонено операций: ${item.money_decisions.filter((choice) => choice.classification === "unknown" && choice.status === "confirmed").length}` : ""}`}
                  </span>
                  {month.status === "draft" && item.kind !== "investment_pdf" && (
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={
                        blocked ||
                        deletingProof ||
                        (item.kind === "mybroker_xml" && !item.deletable)
                      }
                      title={
                        item.kind === "mybroker_xml" && !item.deletable
                          ? "Финансовые факты уже используют эту выписку; удаление здесь заблокировано."
                          : undefined
                      }
                      onClick={() => setDeleteFile(item)}
                    >
                      Удалить файл
                    </Button>
                  )}
                  {month.status === "draft" && item.kind === "investment_pdf" && (
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={blocked || deletingProof}
                      onClick={() => setDeleteFile(item)}
                    >
                      Удалить файл
                    </Button>
                  )}
                  {item.kind === "income_pdf" && item.state !== "financial_data_accepted" && (
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={blocked || reviewDisabled}
                      onClick={() => review(item)}
                    >
                      Проверить выплаты
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p>Для месяца ещё нет сохранённых файлов.</p>
          )}
          <ConfirmDialog
            open={deleteFile !== null}
            title="Удалить сохранённый файл?"
            description={
              deleteFile?.kind === "mybroker_xml"
                ? "XML исчезнет из текущего списка месяца. Будут сняты только его собственные записи и позиции; ручные и подтверждённые другими источниками данные останутся."
                : deleteFile?.kind === "income_pdf"
                  ? "Сверка PDF будет снята. Удалятся только выплаты, созданные исключительно этим отчётом; существующие выплаты, которые он подтверждает, останутся."
                  : "Будет снято только доказательство этого PDF. Денежные записи, позиции и сделки не изменятся. Оригинал остаётся у тебя."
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
                  setDeleteFile(null);
                  setWorkflow(null);
                  await Promise.all([
                    client.invalidateQueries({ queryKey: ["broker-sources", month.id] }),
                    client.invalidateQueries({ queryKey: ["source-returns"] }),
                    client.invalidateQueries({ queryKey: ["returns"] }),
                  ]);
                })
                .catch(() => setMessages(["Не удалось безопасно удалить этот файл."]))
                .finally(() => setDeletingProof(false));
            }}
          />
        </section>
        {uncertain && (
          <button type="button" disabled={busy} onClick={() => void recover()}>
            {copy.recover}
          </button>
        )}
        {retry && !uncertain && (
          <button type="button" disabled={blocked} onClick={() => void submit(retry)}>
            {copy.retry}
          </button>
        )}
        {query.isError && (
          <p role="status">
            {copy.readFailed}{" "}
            <button type="button" onClick={() => void query.refetch()}>
              {copy.refresh}
            </button>
          </p>
        )}
      </section>
      <details open={month.status === "closed"}>
        <summary>Подробности источников и исправление сопоставлений</summary>
        {investmentFiles.map(({ file, document_sha256 }) => (
          <p key={document_sha256}>
            {file.name} · инвестиционный отчёт{" "}
            <Button
              type="button"
              variant="secondary"
              disabled={blocked}
              onClick={() => {
                setInvestmentPdf(file);
                investmentStep.current?.focus();
              }}
            >
              Перейти к сверке выплат
            </Button>
          </p>
        ))}
        <section aria-labelledby="broker-review-heading" className={workspaceStyles.workArea}>
          <h3 id="broker-review-heading">Сохранённые источники месяца</h3>
          {!!step?.attention_count && <p role="status">Есть замечания: {step.attention_count}</p>}
          {query.isPending && <p role="status">{copy.loading}</p>}
          {query.isSuccess && !items.length && <p>Здесь появятся выписки после загрузки.</p>}
          {groups.size > 0 && (
            <ul aria-label="Выписки по счетам" className={workspaceStyles.statementFiles}>
              {[...groups.entries()].map(([key, versions]) => {
                const [latest, ...older] = versions.map((item, index) => ({
                  item,
                  number: versions.length - index,
                  state: statementState(item),
                }));
                const accepted = older.filter((version) => version.state.accepted);
                const archived = older.filter((version) => !version.state.accepted);
                return (
                  <li key={key}>
                    <div className={workspaceStyles.statementIdentity}>
                      <strong>{slotLabel(latest.item)}</strong>
                      {older.length > 0 && (
                        <small className={styles.contractNumber}>
                          Последняя загрузка · версия {latest.number}
                        </small>
                      )}
                    </div>
                    {statementAction(latest.item, latest.state)}
                    {accepted.length > 0 && (
                      <ul
                        aria-label="Принятые предыдущие версии"
                        className={`${workspaceStyles.statementFiles} ${workspaceStyles.acceptedStatements}`}
                      >
                        {accepted.map((version) => (
                          <li key={version.item.intake_id}>
                            <strong>Принятая выписка · версия {version.number}</strong>
                            {statementAction(version.item, version.state)}
                          </li>
                        ))}
                      </ul>
                    )}
                    {archived.length > 0 && (
                      <details>
                        <summary>Предыдущие версии · {archived.length}</summary>
                        <ul className={workspaceStyles.statementFiles}>
                          {archived.map((version) => (
                            <li key={version.item.intake_id}>
                              <span>
                                Версия {version.number} · {formatDate(version.item.covered_from)} —{" "}
                                {formatDate(version.item.covered_to)}
                              </span>
                              {statementAction(version.item, version.state)}
                            </li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          {monthReview}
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
          {pdf && (
            <details open>
              <summary>{copy.pdfReview}</summary>
              <button type="button" disabled={applying} onClick={() => setFinishPdf(true)}>
                {copy.finishReview}
              </button>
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
            </details>
          )}
        </section>
        <section
          aria-labelledby="broker-investment-heading"
          ref={investmentStep}
          tabIndex={-1}
          className={workspaceStyles.workArea}
        >
          <h3 id="broker-investment-heading">Сверка выплат с инвестиционным PDF</h3>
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
                }}
              />
            </fieldset>
          )}
          <SavedInvestmentReports
            monthAccounts={investmentAccounts}
            period={`${String(month.year)}-${String(month.month).padStart(2, "0")}`}
          />
        </section>
      </details>
      <details>
        <summary>Подробнее о разборе файлов</summary>
        {(remarkRows.length > 0 || step?.state === "attention") && (
          <section aria-label="Замечания к выпискам">
            <h3>Замечания к выпискам · {remarkRows.length}</h3>
            {remarkRows.length > 0 && <ul>{remarkRows}</ul>}
          </section>
        )}
        {items
          .filter((item) => item.information_codes?.length)
          .map((item) => (
            <p key={item.document_sha256}>
              {slotLabel(item)} · {copy.structureInfo}{" "}
              <code>{item.information_codes?.join(", ")}</code>
            </p>
          ))}
        {children}
      </details>
    </div>
  );
}
