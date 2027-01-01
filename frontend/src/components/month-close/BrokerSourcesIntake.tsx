import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { listAccounts } from "../../api/accounts";
import { listBrokerIdentityMappings } from "../../api/brokerIdentityMappings";
import {
  acceptBrokerSourceFunding,
  acceptBrokerSourceOperation,
  accountForReview,
  type BrokerSourceFundingReview,
  type BrokerWorkflowResult,
  confirmBrokerSourceFunding,
  payoutCountLabel,
  processBrokerMonthlyFiles,
  splitBrokerOperationIssues,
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
import {
  brokerWorkflowIdentityKey,
  brokerWorkflowResultsEqual,
  clearBrokerWorkflowFinancialFacts,
  markBrokerXmlMissingFromReadback,
  markBrokerXmlSourceReadUnavailable,
  mergeBrokerWorkflowFiles,
  PAYOUT_READ_UNCONFIRMED_PHASE,
  projectBrokerWorkflowResult,
  projectBrokerXmlSourceRow,
  sameWorkflowSource,
} from "../../api/brokerWorkflowProjection";
import { listCashBalances } from "../../api/cash";
import { listInstruments } from "../../api/instruments";
import { listInvestmentFlows } from "../../api/investmentFlows";
import type { MonthChecklistStep } from "../../api/monthCloseWorkflow";
import { readSourceIntake, type SourceIntake } from "../../api/sourceIntake";
import { confirmStatementApply } from "../../api/statementImportVerification";
import type { CloseReadinessItem, ReportingMonth } from "../../api/types";
import { formatDate } from "../../lib/format";
import { brokerSourceTitle } from "../../lib/ownerCopy";
import { UNAVAILABLE_REASON } from "../../lib/reasonCopy";
import { useSelectedBrokerFiles } from "../../ui-v2/IntakeFiles";
import workspaceStyles from "../../ui-v2/UiV2MonthWorkspace.module.css";
import { UiV2Loading } from "../../ui-v2/UiV2StateBlocks";
import { moneyText } from "../../ui-v2/valueFormat";
import { SavedInvestmentReports } from "../SavedInvestmentReports";
import { SourceReportPreviewPanel } from "../SourceReportPreviewPanel";
import { StatementImportPanel } from "../StatementImportPanel";
import { Button, ConfirmDialog } from "../ui";
import { brokerMonthQuery } from "./BrokerMonthReview";
import { BrokerPackageReview } from "./BrokerPackageReview";
import { BrokerSourcesDecisionList } from "./BrokerSourcesDecisionList";
import { BrokerSourcesFileTable } from "./BrokerSourcesFileTable";
import { BrokerSourcesFundingDialog } from "./BrokerSourcesFundingDialog";
import { BrokerSourcesResult } from "./BrokerSourcesResult";
import { closedFindingCopy, brokerIntakeCopy as copy } from "./ownerCopy";
import styles from "./SourceIntakeUpload.module.css";

type Original = { file: File; document_sha256: string; filename_digest: string };
type Attempt = { originals: Original[]; requestId: string };
type SourceIdentity = Pick<BrokerSource, "intake_id" | "document_sha256" | "filename_digest">;
const matches = (item: BrokerSource, original: Original) =>
  item.document_sha256 === original.document_sha256 &&
  item.filename_digest === original.filename_digest;
function matchesSourceIdentity(item: BrokerSource, identity: SourceIdentity) {
  if (identity.intake_id !== null) return item.intake_id === identity.intake_id;
  return (
    item.document_sha256 === identity.document_sha256 &&
    item.filename_digest === identity.filename_digest
  );
}

function matchesWorkflowFile(row: BrokerWorkflowResult["files"][number], item: BrokerSource) {
  return sameWorkflowSource(row, {
    intakeId: item.intake_id ?? undefined,
    sourceKind: item.kind,
    documentSha256: item.document_sha256,
    filenameDigest: item.filename_digest,
  });
}

function completeInvestmentProof(item: BrokerSource) {
  return (
    item.proof_state === "current" &&
    item.exceptions.length === 0 &&
    item.row_count != null &&
    item.accepted_count === item.row_count &&
    item.xml_count != null &&
    item.xml_linked_count === item.xml_count
  );
}

function fundingAttemptKey(
  monthId: number,
  source: BrokerSource,
  operation: BrokerSourceOperation,
) {
  if (source.intake_id === null) return null;
  return `broker-source-funding:${monthId}:${source.intake_id}:${operation.occurrence.import_id}:${operation.occurrence.ordinal}`;
}

function operationCountLabel(count: number) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  const noun =
    mod100 >= 11 && mod100 <= 14
      ? "операций"
      : mod10 === 1
        ? "операция"
        : mod10 >= 2 && mod10 <= 4
          ? "операции"
          : "операций";
  return `${count} ${noun}`;
}

function payoutDecisionNoun(count: number) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  const noun =
    mod100 >= 11 && mod100 <= 14
      ? "выплат"
      : mod10 === 1
        ? "выплата"
        : mod10 >= 2 && mod10 <= 4
          ? "выплаты"
          : "выплат";
  return `${count} ${noun}`;
}

function payoutDecisionLabel(count: number) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  const verb = mod10 === 1 && !(mod100 >= 11 && mod100 <= 14) ? "ждёт" : "ждут";
  return `${payoutDecisionNoun(count)} ${verb} решения ниже`;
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
        `Сумма: ${moneyText({ amount: issue.amount, currency: issue.currency ?? "валюта неизвестна" })}. `}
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
  const [packagePending, setPackagePending] = useState(false);
  const [packageDirty, setPackageDirty] = useState(false);
  const [xmlFiles, setXmlFiles] = useState<File[]>([]);
  const [applying, setApplying] = useState(false);
  const [uncertain, setUncertain] = useState<Attempt | null>(null);
  const [retry, setRetry] = useState<Attempt | null>(null);
  const [messages, setMessages] = useState<string[]>([]);
  const [workflow, setWorkflow] = useState<BrokerWorkflowResult | null>(null);
  const workflowRef = useRef(workflow);
  workflowRef.current = workflow;
  const [sourceReadUnconfirmed, setSourceReadUnconfirmed] = useState(false);
  const sourceReadRequestGeneration = useRef(0);
  const sourceReadSuccessGeneration = useRef(0);
  const sourceReadFailureGeneration = useRef(0);
  const sourceReadExpectedIdentity = useRef<SourceIdentity | null>(null);
  const recordSourceReadFailure = useCallback((expected?: SourceIdentity | null) => {
    sourceReadFailureGeneration.current = sourceReadRequestGeneration.current;
    if (expected !== undefined) sourceReadExpectedIdentity.current = expected;
    setSourceReadUnconfirmed(true);
  }, []);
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
  const [fundingAttestation, setFundingAttestation] = useState(false);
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
  async function readSourceSnapshot(signal?: AbortSignal) {
    const generation = ++sourceReadRequestGeneration.current;
    const result = await readBrokerSources(month.id, signal);
    if (result.reporting_month_id !== month.id || !Array.isArray(result.items))
      throw new Error(copy.readFailed);
    sourceReadSuccessGeneration.current = generation;
    return result;
  }
  const query = useQuery({
    queryKey: ["broker-sources", month.id],
    queryFn: async ({ signal }) => {
      return readSourceSnapshot(signal);
    },
    networkMode: "always",
    retry: 2,
    retryDelay: (attempt) => 250 * 2 ** attempt,
  });
  async function retrySourceRead() {
    const refreshed = await query.refetch();
    const expected = sourceReadExpectedIdentity.current;
    const expectedWasRead =
      expected === null ||
      refreshed.data?.items.some((item) => matchesSourceIdentity(item, expected)) === true;
    if (refreshed.isSuccess && refreshed.data && expectedWasRead) {
      sourceReadExpectedIdentity.current = null;
      sourceReadFailureGeneration.current = sourceReadSuccessGeneration.current;
      setSourceReadUnconfirmed(false);
      setMessages([]);
    }
  }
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
    if (
      query.isError &&
      !query.isFetching &&
      sourceReadSuccessGeneration.current < sourceReadRequestGeneration.current
    ) {
      recordSourceReadFailure();
      return;
    }
    const expected = sourceReadExpectedIdentity.current;
    const expectedWasRead =
      expected === null || query.data?.items.some((item) => matchesSourceIdentity(item, expected));
    if (
      sourceReadUnconfirmed &&
      query.isSuccess &&
      !query.isFetching &&
      sourceReadSuccessGeneration.current > sourceReadFailureGeneration.current &&
      expectedWasRead
    ) {
      sourceReadExpectedIdentity.current = null;
      setSourceReadUnconfirmed(false);
    }
  }, [
    query.isError,
    query.isSuccess,
    query.isFetching,
    query.data,
    sourceReadUnconfirmed,
    recordSourceReadFailure,
  ]);
  useEffect(() => {
    onPendingChange?.(
      busy ||
        applying ||
        proofPending ||
        packagePending ||
        deletingProof ||
        decliningOperation !== null ||
        uncertain !== null ||
        confirmingFunding ||
        acceptingOperation !== null,
    );
    return () => onPendingChange?.(false);
  }, [
    busy,
    applying,
    proofPending,
    packagePending,
    deletingProof,
    decliningOperation,
    uncertain,
    confirmingFunding,
    acceptingOperation,
    onPendingChange,
  ]);
  useEffect(() => {
    onDirtyChange?.(pdf !== null || fundingConfirmation !== null || packageDirty);
    return () => onDirtyChange?.(false);
  }, [pdf, fundingConfirmation, packageDirty, onDirtyChange]);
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
  // reload or a separate Money review. Rebuilding never initiates a write.
  useEffect(() => {
    if (
      busy ||
      query.isError ||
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
      const xmlCandidates = saved
        .filter((item) => item.kind === "mybroker_xml")
        .sort((a, b) => (a.intake_id ?? 0) - (b.intake_id ?? 0))
        .map((item) => {
          const storedId =
            (item.intake_id === null ? null : accountByIntake?.[item.intake_id]) ?? item.account_id;
          const account = accountForReview(
            { ...item, account_id: storedId ?? null },
            mappings.data,
            accounts.data,
          );
          const receiptCandidates = batches.data.filter(
            (batch) => batch.accepted.document?.document_sha256 === item.document_sha256,
          );
          const receipt = account
            ? receiptCandidates.find((batch) => batch.account_id === account.id)
            : receiptCandidates.length === 1
              ? receiptCandidates[0]
              : undefined;
          return { item, account, receipt };
        });
      const latestAcceptedByAccount = new Map<number, (typeof xmlCandidates)[number]>();
      const latestUnacceptedByKey = new Map<string, (typeof xmlCandidates)[number]>();
      for (const candidate of xmlCandidates) {
        const key = candidate.receipt
          ? `account:${candidate.receipt.account_id}`
          : candidate.account
            ? `account:${candidate.account.id}`
            : candidate.item.slot;
        if (candidate.receipt) {
          const prior = latestAcceptedByAccount.get(candidate.receipt.account_id);
          if ((candidate.item.intake_id ?? 0) > (prior?.item.intake_id ?? -1))
            latestAcceptedByAccount.set(candidate.receipt.account_id, candidate);
        } else {
          const prior = latestUnacceptedByKey.get(key);
          if ((candidate.item.intake_id ?? 0) > (prior?.item.intake_id ?? -1))
            latestUnacceptedByKey.set(key, candidate);
        }
      }
      const relevantXml = xmlCandidates.filter((candidate) => {
        const itemSequence = candidate.item.intake_id ?? 0;
        if (candidate.receipt)
          return latestAcceptedByAccount.get(candidate.receipt.account_id) === candidate;
        const prior = workflowRef.current?.files.find((row) =>
          matchesWorkflowFile(row, candidate.item),
        );
        if (
          prior?.financialReadbackVerified === true ||
          prior?.positions != null ||
          prior?.trades != null ||
          prior?.endingCash != null ||
          prior?.confirmedPayoutCount != null
        )
          return true;
        const accountId = candidate.account?.id;
        const activeAccepted =
          accountId == null ? undefined : latestAcceptedByAccount.get(accountId);
        if (activeAccepted) return itemSequence > (activeAccepted.item.intake_id ?? 0);
        const key = accountId == null ? candidate.item.slot : `account:${accountId}`;
        return latestUnacceptedByKey.get(key) === candidate;
      });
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
      for (const { item, receipt } of relevantXml) {
        if (!receipt) {
          const previous = workflowRef.current?.files.find((row) => matchesWorkflowFile(row, item));
          const hadConfirmedFinancialFacts =
            previous != null &&
            (previous.financialReadbackVerified === true ||
              (previous.confirmed?.length ?? 0) > 0 ||
              previous.accountId != null ||
              previous.positions != null ||
              previous.trades != null ||
              previous.endingCash != null ||
              previous.confirmedPayoutCount != null);
          const previousWithoutFinancialFacts = previous
            ? clearBrokerWorkflowFinancialFacts(previous)
            : undefined;
          const unresolvedFinancialWrite =
            previous?.status === "unconfirmed" &&
            previous.unconfirmed != null &&
            previous.unconfirmed !== "списка источников" &&
            previous.unconfirmed !== PAYOUT_READ_UNCONFIRMED_PHASE;
          const sourceRecovered = previous?.unconfirmed === "списка источников";
          const row: BrokerWorkflowResult["files"][number] = {
            ...previousWithoutFinancialFacts,
            name: item.filename || "Выписка",
            status: unresolvedFinancialWrite
              ? "unconfirmed"
              : hadConfirmedFinancialFacts
                ? "partial"
                : sourceRecovered
                  ? "saved"
                  : (previous?.status ?? (item.operation_issues?.length ? "partial" : "saved")),
            summary: unresolvedFinancialWrite
              ? `Финансовая запись (${previousWithoutFinancialFacts?.unconfirmed ?? ""}) не подтверждена актуальным чтением; для этой версии XML нет активной финансовой записи.`
              : hadConfirmedFinancialFacts
                ? "Сохранённый XML не связан с принятой финансовой записью; финансовые показатели не подтверждены."
                : !sourceRecovered && previous?.summary?.trim()
                  ? previous.summary
                  : "Оригинал сохранён; финансовая запись для этой версии не подтверждена.",
            identityKey: brokerWorkflowIdentityKey({
              intakeId: item.intake_id ?? undefined,
              documentSha256: item.document_sha256,
              filenameDigest: item.filename_digest,
            }),
            documentSha256: item.document_sha256,
            filenameDigest: item.filename_digest,
            intakeId: item.intake_id ?? undefined,
            payouts: "не подтверждены чтением",
            payoutsStatus: "unavailable",
            financialReadbackVerified: unresolvedFinancialWrite ? false : undefined,
            unconfirmed: unresolvedFinancialWrite
              ? previousWithoutFinancialFacts?.unconfirmed
              : undefined,
            operationIssues: item.operation_issues ?? [],
          };
          files.push(projectBrokerXmlSourceRow(row, item));
          continue;
        }
        let endingCash: string | null =
          receipt.accepted.cash_reconciliation?.statement_amount ?? null;
        let payouts = "не подтверждены чтением";
        let confirmedPayoutCount: number | null = null;
        try {
          const [cashRows, flows] = await Promise.all([
            listCashBalances(month.id),
            listInvestmentFlows(month.id, receipt.account_id),
          ]);
          const balance = cashRows.find((row) => row.id === receipt.accepted.cash_id);
          if (balance)
            endingCash =
              typeof balance.amount === "string" ? balance.amount : balance.amount.amount;
          confirmedPayoutCount = flows.filter(
            (flow) => flow.flow_type === "coupon" || flow.flow_type === "dividend",
          ).length;
          payouts = payoutCountLabel(confirmedPayoutCount);
        } catch {
          // Keep only the values confirmed by the exact saved receipt.
        }
        const account = accounts.data.find((row) => row.id === receipt.account_id);
        const operationIssues = (item.operation_issues ?? []).map((operation) => ({
          ...operation,
          declined: item.money_decisions?.some(
            (choice) =>
              choice.ordinal === operation.occurrence.ordinal &&
              choice.classification === "unknown" &&
              choice.status === "confirmed",
          ),
        }));
        const { payoutIssues } = splitBrokerOperationIssues(operationIssues);
        if (payoutIssues.length) payouts = "Нужна проверка";
        const row: BrokerWorkflowResult["files"][number] = {
          name: item.filename || "Выписка",
          identityKey: brokerWorkflowIdentityKey({
            intakeId: item.intake_id ?? undefined,
            documentSha256: item.document_sha256,
            filenameDigest: item.filename_digest,
          }),
          documentSha256: item.document_sha256,
          filenameDigest: item.filename_digest,
          intakeId: item.intake_id ?? undefined,
          status: operationIssues.length ? "partial" : "processed",
          summary: "",
          ...(item.review_issues?.length ? { issues: item.review_issues } : {}),
          ...(operationIssues.length ? { operationIssues } : {}),
          accountId: receipt.account_id,
          accountName: account?.name ?? "Счёт",
          positions: receipt.accepted.position_ids.length,
          trades: receipt.accepted.trade_ids.length,
          endingCash,
          ...(confirmedPayoutCount == null ? {} : { confirmedPayoutCount }),
          payouts,
          financialReadbackVerified: true,
          payoutsStatus: payoutIssues.length
            ? "needs_review"
            : payouts === "не подтверждены чтением"
              ? "unavailable"
              : "ready",
        };
        files.push(projectBrokerXmlSourceRow(row, item));
      }
      for (const report of reports) {
        const pdfRows = report.row_count;
        const pdfMatched = report.accepted_count;
        const xmlPayouts = report.xml_count;
        const xmlLinked = report.xml_linked_count;
        const stale =
          report.proof_state !== "current" ||
          report.exceptions.includes("investment_proof_dependencies_changed");
        const invalidPayoutRows = report.exceptions.includes("pdf_payout_row_invalid");
        const countsAvailable =
          pdfRows != null && pdfMatched != null && xmlPayouts != null && xmlLinked != null;
        const unique =
          reports.filter((other) => other.document_sha256 === report.document_sha256).length === 1;
        files.push({
          name: report.filename || "Инвестиционный PDF",
          sourceKind: "investment_pdf",
          documentSha256: report.document_sha256,
          filenameDigest: report.filename_digest,
          identityKey: `investment:${report.document_sha256}`,
          proofIds: [report.head_seq],
          status: unique && completeInvestmentProof(report) ? "processed" : "partial",
          summary: invalidPayoutRows
            ? "Сверка неполная: в инвестиционном PDF есть неразборчивые строки выплат."
            : stale
              ? `Сверка PDF устарела после изменения источника; текущее число связей не подтверждено.`
              : countsAvailable
                ? `Сверка выплат: PDF ${pdfMatched}/${pdfRows} строк; XML ${xmlLinked}/${xmlPayouts} выплат связаны. Это сверка, не денежная запись.`
                : "Сверка PDF сохранена, но число совпадений ещё не подтверждено. Это сверка, не денежная запись.",
        });
      }
      for (const item of incomeReports) {
        const accepted = item.accepted_count ?? 0;
        const count = item.row_count ?? 0;
        files.push({
          name: item.filename || "Депозитарный PDF",
          identityKey: brokerWorkflowIdentityKey({
            documentSha256: item.document_sha256,
            filenameDigest: item.filename_digest,
          }),
          documentSha256: item.document_sha256,
          filenameDigest: item.filename_digest,
          status: count > 0 && accepted === count ? "processed" : "partial",
          summary:
            count > 0 && accepted === count
              ? `Депозитарный PDF: ${accepted}/${count} записей подтверждены. Это доказательство выплат, денежные записи проверяются отдельно.`
              : `Депозитарный PDF: подтверждено ${accepted}/${count}; оставшиеся строки требуют сверки.`,
        });
      }
      if (!active) return;
      const currentWorkflow = workflowRef.current;
      const serverPresentXmlIdentityKeys = new Set(
        saved
          .filter((item) => item.kind === "mybroker_xml")
          .flatMap((item) => [
            ...(item.intake_id == null
              ? []
              : [brokerWorkflowIdentityKey({ intakeId: item.intake_id })]),
            ...(item.document_sha256 == null || item.filename_digest == null
              ? []
              : [
                  brokerWorkflowIdentityKey({
                    documentSha256: item.document_sha256,
                    filenameDigest: item.filename_digest,
                  }),
                ]),
          ]),
      );
      const reconciled = currentWorkflow
        ? mergeBrokerWorkflowFiles(currentWorkflow.files, files, serverPresentXmlIdentityKeys)
        : files;
      if (!reconciled.length) return;
      const projected = projectBrokerWorkflowResult(reconciled);
      if (!brokerWorkflowResultsEqual(currentWorkflow, projected)) setWorkflow(projected);
    })();
    return () => {
      active = false;
    };
  }, [
    busy,
    query.isError,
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
        ...originals.current.filter(
          (value) =>
            value.document_sha256 !== original.document_sha256 ||
            value.filename_digest !== original.filename_digest,
        ),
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
    }
    client.setQueryData(["broker-sources", month.id], result);
    await client.invalidateQueries({ queryKey: ["source-intakes"] });
  }
  async function submit(attempt: Attempt) {
    if (
      running.current ||
      disabled ||
      proofPending ||
      packagePending ||
      month.status === "closed" ||
      pdf
    )
      return;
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
      const result = await readSourceSnapshot();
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
          ...new Map(
            routed.map((value) => [`${value.document_sha256}:${value.filename_digest}`, value]),
          ).values(),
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
          attempt.originals.map((original, index) => ({
            index,
            documentSha256: original.document_sha256,
            filenameDigest: original.filename_digest,
          })),
        );
        let finalRows: BrokerWorkflowResult["files"] = processed.files.map((row, uploadIndex) => {
          const original = attempt.originals[uploadIndex];
          const documentSha256 = row.documentSha256 ?? original?.document_sha256;
          const filenameDigest = row.filenameDigest ?? original?.filename_digest;
          return {
            ...row,
            attemptNeedsReview: row.attemptNeedsReview ?? row.status === "partial",
            uploadIndex: row.uploadIndex ?? uploadIndex,
            ...(documentSha256 ? { documentSha256 } : {}),
            ...(filenameDigest ? { filenameDigest } : {}),
            identityKey:
              row.identityKey ??
              brokerWorkflowIdentityKey({
                uploadIndex,
                intakeId: row.intakeId,
                documentSha256,
                filenameDigest,
              }),
          };
        });
        try {
          const refreshed = await readSourceSnapshot();
          if (refreshed.reporting_month_id !== month.id) throw new Error(copy.readFailed);
          client.setQueryData(["broker-sources", month.id], refreshed);
          sourceReadExpectedIdentity.current = null;
          setSourceReadUnconfirmed(false);
          finalRows = finalRows.map((row) => {
            const uploadIndex = row.uploadIndex;
            const expectedXml =
              uploadIndex != null &&
              ack.results.find((outcome) => outcome.index === uploadIndex)?.item?.kind ===
                "mybroker_xml";
            if (!expectedXml) return row;
            const item = refreshed.items.find(
              (candidate) =>
                candidate.kind === "mybroker_xml" &&
                (row.intakeId != null
                  ? candidate.intake_id === row.intakeId
                  : row.documentSha256 != null &&
                    row.filenameDigest != null &&
                    candidate.document_sha256 === row.documentSha256 &&
                    candidate.filename_digest === row.filenameDigest),
            );
            return item
              ? projectBrokerXmlSourceRow(row, item)
              : markBrokerXmlMissingFromReadback(row);
          });
        } catch {
          recordSourceReadFailure();
          finalRows = finalRows.map((row) => {
            const uploadIndex = row.uploadIndex;
            return uploadIndex != null &&
              ack.results.find((outcome) => outcome.index === uploadIndex)?.item?.kind ===
                "mybroker_xml"
              ? markBrokerXmlSourceReadUnavailable(row)
              : row;
          });
        }
        const rowsByIndex = new Map(finalRows.map((row) => [row.uploadIndex, row]));
        const completeRows = attempt.originals.map((original, index) => {
          const row = rowsByIndex.get(index);
          if (row) return row;
          const outcome = ack.results.find((resultRow) => resultRow.index === index);
          return {
            name: original.file.name,
            status: "partial" as const,
            summary:
              outcome?.error?.message ??
              "Файл принят, но его результат не подтверждён повторным чтением.",
            uploadIndex: index,
            documentSha256: original.document_sha256,
            filenameDigest: original.filename_digest,
            identityKey: brokerWorkflowIdentityKey({
              uploadIndex: index,
              documentSha256: original.document_sha256,
              filenameDigest: original.filename_digest,
            }),
          };
        });
        setWorkflow(projectBrokerWorkflowResult(completeRows));
        // BrokerMonth/Money/proof writes happen after the initial upload GET.
        // Refresh the persisted file list only after those writers finish so a
        // newly current PDF proof does not remain displayed as stale in cache.
        await Promise.all([
          client.invalidateQueries({ queryKey: ["broker-sources", month.id] }),
          client.invalidateQueries({ queryKey: ["broker-months", month.id] }),
          client.invalidateQueries({ queryKey: ["broker-identity-mappings", "alfa_mybroker"] }),
        ]);
      } catch (error) {
        setWorkflow(
          projectBrokerWorkflowResult(
            attempt.originals.map(({ file, document_sha256, filename_digest }, uploadIndex) => {
              const outcome = ack.results.find((row) => row.index === uploadIndex);
              const routed = outcome?.error?.code === "broker_source_investment_pdf";
              const failed = outcome?.error != null && !routed;
              return {
                name: file.name,
                status: failed ? "failed" : routed ? "saved" : "unconfirmed",
                ...(failed || routed ? {} : { unconfirmed: "финансовые записи" }),
                summary: failed
                  ? (outcome.error?.message ?? copy.readFailed)
                  : routed
                    ? "Инвестиционный PDF принят для сверки."
                    : error instanceof Error
                      ? error.message
                      : copy.readFailed,
                uploadIndex,
                documentSha256: document_sha256,
                filenameDigest: filename_digest,
                identityKey: brokerWorkflowIdentityKey({
                  uploadIndex,
                  documentSha256: document_sha256,
                  filenameDigest: filename_digest,
                }),
              };
            }),
          ),
        );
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
      const result = await readSourceSnapshot();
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
      packagePending ||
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
  const selected = useSelectedBrokerFiles(month.id);
  const intakeXml = selected.originals.filter((f) => /\.xml$/i.test(f.name));
  const intakePdf = selected.originals.find((f) => /\.pdf$/i.test(f.name));
  const items = !query.isError ? (query.data?.items ?? []) : [];
  const blocked =
    disabled ||
    busy ||
    applying ||
    proofPending ||
    packagePending ||
    sourceReadUnconfirmed ||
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
          setFundingAttestation(false);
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
  async function refreshSourceAfterFinancialWrite(source: BrokerSource) {
    let refreshed: BrokerSources;
    try {
      refreshed = await readSourceSnapshot();
      if (refreshed.reporting_month_id !== month.id) throw new Error(copy.readFailed);
    } catch (error) {
      recordSourceReadFailure(source);
      throw new Error(
        `Запись отправлена, но обновление источника не подтверждено чтением. Повтори чтение; финансовая запись повторно не отправлялась. ${error instanceof Error ? error.message : copy.readFailed}`,
      );
    }
    const updated = refreshed.items.find((item) => matchesSourceIdentity(item, source));
    if (!updated) {
      recordSourceReadFailure(source);
      throw new Error(
        "Запись отправлена, но ожидаемый источник отсутствует в повторном чтении. Данные не обновлены; повтори чтение без повторной отправки записи.",
      );
    }
    sourceReadExpectedIdentity.current = null;
    setSourceReadUnconfirmed(false);
    client.setQueryData(["broker-sources", month.id], refreshed);
    await Promise.all([
      client.invalidateQueries({ queryKey: ["broker-sources", month.id] }),
      client.invalidateQueries({ queryKey: ["broker-months", month.id] }),
      client.invalidateQueries({ queryKey: ["source-intakes"] }),
    ]);
    return updated;
  }
  async function refreshAcceptedOperation(source: BrokerSource, operation: BrokerSourceOperation) {
    const updated = await refreshSourceAfterFinancialWrite(source);
    if (
      updated.operation_issues?.some(
        (row) =>
          row.occurrence.import_id === operation.occurrence.import_id &&
          row.occurrence.ordinal === operation.occurrence.ordinal,
      )
    )
      throw new Error("Независимое чтение ещё показывает эту операцию как нерешённую.");
  }
  async function confirmExternalFunding() {
    const pending = fundingConfirmation;
    if (!pending || confirmingFunding || month.status !== "draft" || !fundingAttestation) return;
    setConfirmingFunding(true);
    setAcceptingOperation(`${pending.source.intake_id}:${pending.operation.occurrence.ordinal}`);
    setMessages([]);
    try {
      await confirmBrokerSourceFunding(
        pending.review,
        {
          externalSourceConfirmed: true,
          debitAccountConfirmed: true,
          postingDateConfirmed: true,
          amountDirectionConfirmed: true,
        },
        pending.requestId,
      );
      clearFundingAttempt(month.id, pending.source, pending.operation);
      setFundingConfirmation(null);
      await refreshAcceptedOperation(pending.source, pending.operation);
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
      "Выбери тот же файл выписки с прежним именем: после сверки будет принята только эта операция.",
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
      setMessages(["Для принятия выбери один файл выписки."]);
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
          "Выбран другой файл. Операция не записана; выбери исходную выписку с прежним именем.",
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
      accountForReview(
        { ...item, account_id: storedId ?? null },
        mappings.data ?? [],
        accounts.data,
      ) ?? undefined
    );
  }
  const slotLabel = (item: BrokerSource) => {
    if (item.kind === "income_pdf") return "Депозитарный отчёт";
    if (item.kind === "investment_pdf") return "Инвестиционный отчёт";
    const account = recognizedAccount(item);
    return account ? `Выписка · ${account.name}` : "Выписка";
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
    window.requestAnimationFrame(() => {
      const reviewTarget = document.getElementById("month-source-review");
      reviewTarget?.focus({ preventScroll: true });
      reviewTarget?.scrollIntoView?.({ behavior: "smooth", block: "start" });
    });
  }

  async function acceptFundingFromSource(source: BrokerSource, operation: BrokerSourceOperation) {
    const original = originals.current.find((candidate) => matches(source, candidate));
    if (original) {
      await applyOperation(source, operation, original.file, "external_deposit");
      return;
    }
    setPendingOperation({ source, operation, mode: "external_deposit" });
    setMessages([
      "Выбери тот же файл выписки с прежним именем: после проверки будет записано только это внешнее пополнение.",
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
      const currentSource = await refreshSourceAfterFinancialWrite(source);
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
          "Связка бумаги сохранена. Выбери исходную выписку, чтобы записать выплату в месяц.",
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
      await refreshSourceAfterFinancialWrite(source);
    } catch (error) {
      setMessages([error instanceof Error ? error.message : copy.readFailed]);
    } finally {
      setDecliningOperation(null);
    }
  }
  const decisionRows: {
    source: BrokerSource;
    operation: NonNullable<BrokerSource["operation_issues"]>[number];
  }[] = [];
  const decisionKeys = new Set<string>();
  function isPendingDecision(
    source: BrokerSource,
    operation: BrokerSourceOperation & { declined?: boolean },
  ) {
    return (
      !operation.declined &&
      !source.money_decisions?.some(
        (choice) =>
          choice.ordinal === operation.occurrence.ordinal &&
          choice.classification === "unknown" &&
          choice.status === "confirmed",
      )
    );
  }
  for (const source of items) {
    for (const operation of source.operation_issues ?? []) {
      if (!isPendingDecision(source, operation)) continue;
      const key = `${source.document_sha256}:${operation.occurrence.ordinal}`;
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
      if (!isPendingDecision(source, operation)) continue;
      const key = `${source.document_sha256}:${operation.occurrence.ordinal}`;
      if (!decisionKeys.has(key)) {
        decisionRows.push({ source, operation });
        decisionKeys.add(key);
      }
    }
  }
  const pendingPayoutDecisions = decisionRows.filter(
    ({ operation }) =>
      operation.classification === "coupon" || operation.classification === "dividend",
  ).length;
  const decisionDisplayRows = decisionRows.map(({ source, operation }) => {
    const key = `${source.intake_id}:${operation.occurrence.ordinal}`;
    const accountName =
      (operation.account_id === null
        ? null
        : accounts.data?.find((account) => account.id === operation.account_id)?.name) ??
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
    return {
      key,
      source,
      operation,
      accountName,
      actionLabel,
      hasOriginal: originals.current.some((candidate) => matches(source, candidate)),
    };
  });
  function workflowFileFor(item: BrokerSource) {
    const matches = workflow?.files.filter((file) => matchesWorkflowFile(file, item)) ?? [];
    return (
      matches.find((file) => file.status === "unconfirmed") ??
      matches.find((file) => file.investmentProof === "preview_failed") ??
      matches.find((file) => file.status === "partial") ??
      matches[0]
    );
  }
  type SourceStatus = "accepted" | "needs_review" | "error" | "stale";
  function sourceStatus(item: BrokerSource): SourceStatus {
    const workflowRow = workflowFileFor(item);
    if (workflowRow?.status === "failed") return "error";
    if (workflowRow?.status === "unconfirmed") return "needs_review";
    if (item.kind === "investment_pdf") {
      if (item.exceptions.includes("pdf_payout_row_invalid")) return "needs_review";
      if (
        item.proof_state !== "current" ||
        item.exceptions.includes("investment_proof_dependencies_changed")
      )
        return "stale";
      if (!completeInvestmentProof(item) || workflowRow?.status === "partial")
        return "needs_review";
      return "accepted";
    }
    if (workflowRow?.status === "partial") return "needs_review";
    if (item.operation_issues?.some((operation) => isPendingDecision(item, operation)))
      return "needs_review";
    const acceptedReceipt = batches.data?.some(
      (batch) =>
        (batch.status === "draft" || batch.status === "closed") &&
        batch.accepted.document?.document_sha256 === item.document_sha256,
    );
    return item.state === "financial_data_accepted" || acceptedReceipt
      ? "accepted"
      : "needs_review";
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
        !items.some((item) => matchesWorkflowFile(file, item))),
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
  const fileRows = items.map((item) => {
    const workflowRow = workflowFileFor(item);
    const status = sourceStatus(item);
    const pendingOperationCount = decisionRows.filter(
      (decision) => decision.source.intake_id === item.intake_id,
    ).length;
    const pendingPayoutDecisionCount = decisionRows.filter(
      ({ source, operation }) =>
        source.document_sha256 === item.document_sha256 &&
        (operation.classification === "coupon" || operation.classification === "dividend"),
    ).length;
    const workflowIssueSummary =
      workflowRow?.status === "failed"
        ? workflowRow.summary.trim() || "Файл не сохранён."
        : workflowRow?.status === "unconfirmed"
          ? workflowRow.summary.trim() || "Результат обработки не подтверждён чтением."
          : "";
    const pdfStatusSummary = () => {
      if (workflowRow?.investmentProof === "preview_failed") return workflowRow.summary;
      const reused = workflow?.files.some(
        (file) =>
          file.investmentProof === "reused" &&
          file.proofIds?.includes(item.head_seq) &&
          matchesWorkflowFile(file, item),
      )
        ? "Использована ранее сохранённая сверка PDF. "
        : "";
      if (item.exceptions.includes("pdf_payout_row_invalid"))
        return `${reused}Сверка неполная: в инвестиционном PDF есть неразборчивые строки выплат.`;
      if (
        item.proof_state === "stale" ||
        item.exceptions.includes("investment_proof_dependencies_changed")
      )
        return "Сверка PDF устарела после изменения источников.";
      const review =
        workflowRow?.status === "partial" && workflowRow.details?.length
          ? "Часть операций требует сверки."
          : "";
      if (item.row_count === 0) return `${reused}${review || "В PDF нет строк выплат для сверки."}`;
      const pdfCounts =
        item.accepted_count != null && item.row_count != null
          ? `PDF ${item.accepted_count}/${item.row_count}`
          : "Сверка PDF не подтверждена";
      const xmlCounts =
        item.xml_linked_count != null && item.xml_count != null
          ? `XML ${item.xml_linked_count}/${item.xml_count} выплат связаны`
          : "Связи с XML не подтверждены";
      const waiting = pendingPayoutDecisions ? payoutDecisionLabel(pendingPayoutDecisions) : "";
      return reused + [pdfCounts, xmlCounts, waiting, review].filter(Boolean).join(" · ");
    };
    const incomePdfSummary = () => {
      if (item.row_count === 0) return "В депозитарном PDF нет выплат для проверки.";
      if (item.accepted_count == null || item.row_count == null)
        return "Итог сверки депозитарного PDF не подтверждён.";
      return item.accepted_count === item.row_count
        ? `${item.accepted_count} из ${item.row_count} записей подтверждены.`
        : `${item.accepted_count} из ${item.row_count} записей подтверждены · остальные ждут сверки.`;
    };
    const xmlSummary = () => {
      if (workflowRow?.status === "processed") {
        const payoutSummary =
          workflowRow.payoutsStatus === "needs_review"
            ? pendingPayoutDecisionCount > 0
              ? `к решению: ${payoutDecisionNoun(pendingPayoutDecisionCount)}`
              : "выплаты требуют сверки"
            : `выплаты ${workflowRow.payoutsStatus === "ready" ? (workflowRow.payouts ?? "не подтверждены чтением") : "не подтверждены чтением"}`;
        return `${workflowRow.positions == null ? "позиции не подтверждены" : `${workflowRow.positions} поз.`} · ${workflowRow.trades == null ? "сделки не подтверждены" : `сделки: ${workflowRow.trades}`} · остаток ${workflowRow.endingCash == null ? "не подтверждён" : moneyText({ amount: workflowRow.endingCash, currency: "RUB" })} · ${payoutSummary}${workflowRow.fundingTransferStatus === "needs_review" ? " · пополнения требуют проверки" : ""}`;
      }
      if (pendingOperationCount > 0)
        return `Нужно решение: ${operationCountLabel(pendingOperationCount)}.`;
      if (item.state === "financial_data_accepted") return "Финансовые данные выписки приняты.";
      if (item.review_issues?.length)
        return `Есть замечания по строкам: ${item.review_issues.length}.`;
      return "Оригинал сохранён; финансовый итог ещё не подтверждён.";
    };
    const sourceSummary =
      item.kind === "investment_pdf"
        ? pdfStatusSummary()
        : item.kind === "income_pdf"
          ? incomePdfSummary()
          : xmlSummary();
    const workflowPartialSummary =
      workflowRow?.status === "partial" && workflowRow.summary.trim()
        ? workflowRow.summary.trim()
        : "";
    const summary =
      workflowIssueSummary ||
      (workflowPartialSummary && item.kind === "mybroker_xml"
        ? workflowPartialSummary
        : sourceSummary);
    return {
      key: `${item.kind}:${item.document_sha256}:${item.filename_digest}:${item.intake_id ?? "receipt"}`,
      source: item,
      fileType: item.kind === "mybroker_xml" ? ("XML" as const) : ("PDF" as const),
      kindLabel: slotLabel(item),
      filename: item.filename?.trim() || null,
      status,
      summary,
      accountMapping: needsAccountMapping(item),
      accountMappingDisabled: blocked || reviewDisabled,
      deletionReason:
        item.deletable === false ? deleteBlockCopy(item.delete_block_reason ?? "") : undefined,
      deleteDisabled:
        blocked || deletingProof || month.status !== "draft" || item.deletable === false,
    };
  });
  const attentionRows = attentionUploads.map((file) => ({
    key: file.identityKey ?? brokerWorkflowIdentityKey(file),
    name: file.name,
    status: file.status === "failed" ? ("error" as const) : ("needs_review" as const),
    summary: file.summary,
  }));
  const pdfCount = investmentPdfs.reduce((sum, item) => sum + (item.row_count ?? 0), 0);
  const pdfMatched = investmentPdfs.reduce((sum, item) => sum + (item.accepted_count ?? 0), 0);
  const xmlPayoutCount = investmentPdfs.reduce((sum, item) => sum + (item.xml_count ?? 0), 0);
  const xmlLinkedPayoutCount = investmentPdfs.reduce(
    (sum, item) => sum + (item.xml_linked_count ?? 0),
    0,
  );
  const pdfReconciliationAvailable =
    investmentPdfs.length > 0 &&
    investmentPdfs.every((item) => item.accepted_count != null && item.row_count != null);
  const xmlReconciliationAvailable =
    investmentPdfs.length > 0 &&
    investmentPdfs.every((item) => item.xml_count != null && item.xml_linked_count != null);
  const allXmlPayoutsLinked = xmlReconciliationAvailable && xmlLinkedPayoutCount === xmlPayoutCount;
  const staleDependencies = investmentPdfs.some(
    (item) =>
      item.accepted_count == null ||
      item.exceptions.includes("investment_proof_dependencies_changed"),
  );
  const invalidPdfPayoutRows = investmentPdfs.some((item) =>
    item.exceptions.includes("pdf_payout_row_invalid"),
  );
  const checklistAttentionCount =
    month.status === "closed"
      ? (step?.remark_count ?? step?.attention_count ?? 0)
      : (step?.attention_count ?? step?.remark_count ?? 0);
  const unresolvedFileCount =
    fileRows.filter((row) => row.status !== "accepted").length + attentionRows.length;
  const supportingReadsPending =
    items.length > 0 &&
    ((accounts.isPending && !accounts.data) ||
      (mappings.isPending && !mappings.data) ||
      (batches.isPending && !batches.data));
  const supportingReadError =
    items.length > 0 && (accounts.isError || mappings.isError || batches.isError);
  const emptyMonthStatus =
    month.status === "closed" ? "Выписки за этот месяц не загружены" : "Пока ничего не загружено";
  const primaryStatus = query.isError
    ? "Список выписок не подтверждён"
    : supportingReadError
      ? "Сводку по выпискам не удалось подтвердить"
      : (query.isPending && !query.data) || supportingReadsPending
        ? "Проверяем сохранённые выписки…"
        : !items.length && !attentionRows.length
          ? checklistAttentionCount > 0
            ? `${emptyMonthStatus} · есть замечания: ${checklistAttentionCount}`
            : emptyMonthStatus
          : decisionRows.length
            ? `Нужно решение: ${decisionRows.length}`
            : checklistAttentionCount > 0
              ? `Есть замечания: ${checklistAttentionCount}`
              : unresolvedFileCount > 0
                ? `Нужно проверить: ${unresolvedFileCount}`
                : "✓ Все выписки приняты, вопросов нет";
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
            : moneyText({
                amount: fundingConfirmation.operation.signed_amount,
                currency: fundingConfirmation.operation.currency ?? "валюта не известна",
              }),
        narrative: fundingConfirmation.operation.narrative || "В выписке не указано",
      }
    : null;
  return (
    <div className={workspaceStyles.stack}>
      {month.status === "draft" &&
        selected.load.length > 0 &&
        !selected.load.every((f) => originals.current.some((saved) => saved.file === f)) && (
          <Button
            type="button"
            disabled={blocked || !!pendingOperation || packageDirty}
            onClick={() => void choose(selected.load)}
          >
            Загрузить документы из сверки ({selected.load.length})
          </Button>
        )}
      <div className={styles.primaryStatus}>
        <p role="status">
          <strong>{primaryStatus}</strong>
          {month.status === "closed" ? (
            <span className={styles.readOnly}>Месяц закрыт · только просмотр</span>
          ) : null}
        </p>
        {supportingReadError ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() =>
              void Promise.all([accounts.refetch(), mappings.refetch(), batches.refetch()])
            }
          >
            Повторить проверку
          </Button>
        ) : null}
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
            <span>
              {items.length || attentionRows.length
                ? "Загрузить или заменить файлы"
                : "Загрузить файлы (XML и PDF)"}
            </span>
            <span>Перетащи XML или PDF сюда</span>
          </Button>
        )}
      </div>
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
      {busy && <UiV2Loading label="Проверяем файлы…" />}
      {pendingOperation && (
        <p ref={pendingOperationPrompt} role="status">
          Ожидается исходный файл выписки для операции.{" "}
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

      <BrokerSourcesFileTable
        attentionRows={attentionRows}
        error={query.isError}
        refreshUnconfirmed={sourceReadUnconfirmed && !query.isError}
        closed={month.status === "closed"}
        onRetry={() => void retrySourceRead()}
        onDelete={setDeleteFile}
        onMapAccount={(item) => review(item)}
        pending={query.isPending}
        rows={fileRows}
      />
      {month.status === "draft" && items.some((item) => item.kind === "mybroker_xml") && (
        <BrokerPackageReview
          key={month.id}
          monthId={month.id}
          xmlFiles={
            intakeXml.length > xmlFiles.length && xmlFiles.every((f) => intakeXml.includes(f))
              ? intakeXml
              : xmlFiles
          }
          pdf={investmentPdf ?? intakePdf ?? null}
          disabled={
            blocked ||
            (reviewDisabled && !packageDirty) ||
            deletingProof ||
            !!decliningOperation ||
            !!fundingConfirmation
          }
          onPendingChange={setPackagePending}
          onDirtyChange={setPackageDirty}
          onRefresh={async (intakeIds) => {
            const reviewed = items.filter(
              (item) =>
                item.kind === "mybroker_xml" &&
                item.intake_id !== null &&
                intakeIds.includes(item.intake_id),
            );
            const retained = workflowRef.current?.files.filter(
              (file) => !reviewed.some((item) => matchesWorkflowFile(file, item)),
            );
            const remaining = retained?.length ? projectBrokerWorkflowResult(retained) : null;
            workflowRef.current = remaining;
            setWorkflow(remaining);
            await Promise.all([
              client.invalidateQueries({ queryKey: ["broker-sources", month.id] }),
              client.invalidateQueries({ queryKey: ["broker-months", month.id] }),
              client.invalidateQueries({ queryKey: ["source-intakes"] }),
              client.invalidateQueries({ queryKey: ["cash-balances"] }),
              client.invalidateQueries({ queryKey: ["investment-flows"] }),
              client.invalidateQueries({ queryKey: ["source-returns"] }),
              client.invalidateQueries({ queryKey: ["returns"] }),
            ]);
          }}
        />
      )}
      <BrokerSourcesDecisionList
        rows={decisionDisplayRows}
        monthId={month.id}
        monthStatus={month.status}
        blocked={blocked}
        reviewDisabled={reviewDisabled}
        acceptingOperation={acceptingOperation}
        decliningOperation={decliningOperation}
        onAccept={(source, operation) => void acceptFromSource(source, operation)}
        onAcceptFunding={(source, operation) => void acceptFundingFromSource(source, operation)}
        onManualReview={(source) => openManualReview(source, true)}
        onDecline={(source, operation) => void declineOperation(source, operation)}
        onLinkInstrument={(source, operation, instrumentId) =>
          void linkSourceInstrument(source, operation, instrumentId)
        }
      />
      <BrokerSourcesResult
        files={workflow?.files ?? []}
        readError={query.isError || sourceReadUnconfirmed}
      >
        {investmentPdfs.length > 0 ? (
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
                              ? `PDF: ${pdfMatched} из ${pdfCount} строк · выписка: ${xmlLinkedPayoutCount} из ${xmlPayoutCount} выплат связаны`
                              : "Сверка PDF ещё не подтверждена"
                    : "Сверка PDF ещё не подтверждена"}
            </p>
          </section>
        ) : null}
      </BrokerSourcesResult>
      <BrokerSourcesFundingDialog
        open={fundingConfirmation !== null}
        busy={confirmingFunding}
        confirmDisabled={month.status !== "draft" || !fundingAttestation}
        attested={fundingAttestation}
        facts={fundingFacts}
        messages={messages}
        onAttestedChange={setFundingAttestation}
        onCancel={() => {
          if (!confirmingFunding) {
            if (fundingConfirmation)
              clearFundingAttempt(
                month.id,
                fundingConfirmation.source,
                fundingConfirmation.operation,
              );
            setFundingConfirmation(null);
            setFundingAttestation(false);
            setMessages([]);
          }
        }}
        onConfirm={() => void confirmExternalFunding()}
      />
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
          const deletedSource = deleteFile;
          setDeletingProof(true);
          void deleteBrokerSourceFile(month.id, deletedSource)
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
              setWorkflow((current) => {
                if (!current) return null;
                const remaining = current.files.filter((row) => {
                  if (row.status === "failed") return true;
                  if (deletedSource.kind === "investment_pdf")
                    return !matchesWorkflowFile(row, deletedSource);
                  if (deletedSource.intake_id !== null)
                    return row.intakeId !== deletedSource.intake_id;
                  return (
                    row.documentSha256 !== deletedSource.document_sha256 ||
                    row.filenameDigest !== deletedSource.filename_digest
                  );
                });
                return remaining.length ? projectBrokerWorkflowResult(remaining) : null;
              });
            })
            .catch((error) =>
              setMessages([
                error instanceof Error ? error.message : "Не удалось безопасно удалить файл.",
              ]),
            )
            .finally(() => setDeletingProof(false));
        }}
      />

      <details ref={technicalDetails} data-testid="broker-sources-technical-details">
        <summary>Ручной разбор и технические детали</summary>
        <div className={styles.technicalDetails}>
          {monthReview ? <section aria-label="Ручной разбор месяца">{monthReview}</section> : null}
          {children}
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
          {items.some(
            (item) => item.kind === "income_pdf" && item.state !== "financial_data_accepted",
          ) && (
            <section aria-label="Ручная сверка депозитарного PDF">
              <h4>Ручная сверка депозитарного PDF</h4>
              {items
                .filter(
                  (item) => item.kind === "income_pdf" && item.state !== "financial_data_accepted",
                )
                .map((item) => (
                  <div
                    className={styles.reviewRow}
                    key={brokerWorkflowIdentityKey({
                      intakeId: item.intake_id ?? undefined,
                      documentSha256: item.document_sha256,
                      filenameDigest: item.filename_digest,
                    })}
                  >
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
            investmentFiles.map(({ file, document_sha256, filename_digest }) => (
              <div
                className={styles.reviewRow}
                key={brokerWorkflowIdentityKey({
                  documentSha256: document_sha256,
                  filenameDigest: filename_digest,
                })}
              >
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
          >
            <h4>Сверка выплат с инвестиционным PDF</h4>
            {month.status !== "closed" && (
              <fieldset
                className={styles.proofForm}
                disabled={busy || applying || disabled || packagePending || !!pdf || !!uncertain}
              >
                <SourceReportPreviewPanel
                  monthPdf={investmentPdf}
                  xmlFiles={xmlFiles}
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
            <section>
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
    </div>
  );
}
