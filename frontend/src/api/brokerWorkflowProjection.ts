import type { BrokerSource, BrokerSourceOperation } from "./brokerSources";
import { formatMoney } from "../lib/format";

export const PAYOUT_READ_UNCONFIRMED_PHASE = "выплат" as const;

export type BrokerWorkflowFileResult = {
  name: string;
  status: "saved" | "processed" | "reused" | "partial" | "failed" | "unconfirmed";
  summary: string;
  identityKey?: string;
  uploadIndex?: number;
  documentSha256?: string;
  filenameDigest?: string;
  intakeId?: number;
  proofIds?: number[];
  investmentProof?: "awaiting_xml" | "preview_failed" | "saved" | "reused";
  confirmed?: string[];
  unconfirmed?: string;
  attemptNeedsReview?: boolean;
  financialReadbackVerified?: boolean;
  sourceProjectionFingerprint?: string;
  sourceKind?: BrokerSource["kind"];
  details?: string[];
  issues?: BrokerSource["review_issues"];
  operationIssues?: (BrokerSourceOperation & { declined?: boolean })[];
  accountId?: number;
  accountName?: string;
  positions?: number;
  trades?: number;
  endingCash?: string | null;
  confirmedPayoutCount?: number;
  payouts?: string;
  payoutsStatus?: "ready" | "needs_review" | "unavailable";
  fundingTransferStatus?: "needs_review" | "none";
};

export type BrokerWorkflowResult = {
  status: "success" | "partial" | "failed" | "unconfirmed";
  title: string;
  summary: string;
  files: BrokerWorkflowFileResult[];
};

export function brokerWorkflowIdentityKey(identity: {
  uploadIndex?: number;
  intakeId?: number;
  documentSha256?: string;
  filenameDigest?: string;
}) {
  if (identity.uploadIndex != null) {
    return `upload:${identity.uploadIndex}:${identity.documentSha256 ?? ""}:${identity.filenameDigest ?? ""}`;
  }
  if (identity.intakeId != null) return `intake:${identity.intakeId}`;
  if (identity.documentSha256 && identity.filenameDigest)
    return `source:${identity.documentSha256}:${identity.filenameDigest}`;
  return "unidentified-source";
}

export function projectBrokerWorkflowResult(
  inputFiles: BrokerWorkflowFileResult[],
  options: { closedMonth?: boolean } = {},
): BrokerWorkflowResult {
  const files = inputFiles.map((file, index) => ({
    ...file,
    identityKey:
      file.identityKey ??
      brokerWorkflowIdentityKey({
        uploadIndex: file.uploadIndex ?? index,
        intakeId: file.intakeId,
        documentSha256: file.documentSha256,
        filenameDigest: file.filenameDigest,
      }),
  }));
  const processedCount = files.filter(
    (file) => file.status === "processed" || file.status === "reused",
  ).length;
  const failedCount = files.filter((file) => file.status === "failed").length;
  const partialCount = files.filter(
    (file) => file.status === "partial" || file.status === "saved",
  ).length;
  const unconfirmedCount = files.filter((file) => file.status === "unconfirmed").length;
  const allProcessed = files.length > 0 && processedCount === files.length;
  const noFinancialOutcome = processedCount === 0 && partialCount === 0 && unconfirmedCount === 0;
  const status = allProcessed
    ? "success"
    : unconfirmedCount
      ? "unconfirmed"
      : noFinancialOutcome
        ? "failed"
        : "partial";
  const title = options.closedMonth
    ? "Импорт недоступен"
    : allProcessed
      ? "Выписки успешно обработаны"
      : unconfirmedCount
        ? "Результат записи не подтверждён"
        : noFinancialOutcome
          ? "Не удалось обработать выписки"
          : failedCount && processedCount + partialCount > 0
            ? "Часть файлов не сохранена"
            : "Выписки обработаны частично";
  const summary = options.closedMonth
    ? "Месяц закрыт; сохранённые данные не изменены."
    : `${processedCount}/${files.length} файлов получили проверенный финансовый результат${failedCount ? `; ${failedCount} не сохранено` : ""}${partialCount ? `; ${partialCount} требуют разбора` : ""}${unconfirmedCount ? `; ${unconfirmedCount} результатов записи не подтверждено чтением` : ""}.`;
  return { status, title, summary, files };
}

function sourceOperationIssues(source: BrokerSource) {
  return (source.operation_issues ?? []).map((operation) => ({
    ...operation,
    declined: source.money_decisions?.some(
      (choice) =>
        choice.ordinal === operation.occurrence.ordinal &&
        choice.classification === "unknown" &&
        choice.status === "confirmed",
    ),
  }));
}

function sourceProjectionFingerprint(source: BrokerSource) {
  return JSON.stringify({
    intakeId: source.intake_id,
    headSeq: source.head_seq,
    state: source.state,
    exceptions: source.exceptions,
    informationCodes: source.information_codes,
    reviewIssues: source.review_issues,
    operationIssues: source.operation_issues,
    moneyDecisions: source.money_decisions,
  });
}

function payoutDecisionCountLabel(count: number) {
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

function payoutCountFromLabel(value?: string) {
  const match = /^(\d+)(?:\s+записано)?$/.exec(value?.trim() ?? "");
  if (!match) return null;
  const count = Number(match[1]);
  return Number.isSafeInteger(count) ? count : null;
}

function restoredXmlSummary(row: BrokerWorkflowFileResult) {
  if (row.summary !== MISSING_XML_READBACK_SUMMARY) return row.summary;
  return hasUnresolvedFinancialWrite(row)
    ? `Финансовая запись (${row.unconfirmed}) не подтверждена актуальным чтением.`
    : "Оригинал сохранён; финансовая запись для этой версии не подтверждена.";
}

function restoredXmlDetails(row: BrokerWorkflowFileResult) {
  return row.details?.filter((detail) => detail !== MISSING_XML_READBACK_SUMMARY);
}

export function projectBrokerXmlSourceRow(
  row: BrokerWorkflowFileResult,
  source: BrokerSource,
): BrokerWorkflowFileResult {
  const operationIssues = sourceOperationIssues(source);
  const reviewIssues = source.review_issues ?? [];
  const substantiveExceptions = (source.exceptions ?? []).filter(
    (code) => !source.information_codes?.includes(code),
  );
  const onlyInformationalState =
    (source.information_codes?.length ?? 0) > 0 &&
    substantiveExceptions.length === 0 &&
    reviewIssues.length === 0 &&
    operationIssues.length === 0;
  const sourceNeedsReview =
    reviewIssues.length > 0 ||
    substantiveExceptions.length > 0 ||
    (source.state === "needs_decision" && !onlyInformationalState);
  const projectedIssues = reviewIssues.length
    ? reviewIssues
    : substantiveExceptions.map((code) => ({ code }));
  const payoutIssues = operationIssues.filter(
    (operation) => operation.classification === "coupon" || operation.classification === "dividend",
  );
  const fundingIssues = operationIssues.filter((operation) => !payoutIssues.includes(operation));
  const hasConfirmedFacts = row.accountId != null && row.positions != null && row.trades != null;
  const unresolvedEarlierWrite =
    row.unconfirmed != null &&
    row.unconfirmed !== "списка источников" &&
    row.unconfirmed !== PAYOUT_READ_UNCONFIRMED_PHASE;
  const confirmedPayoutCount = row.confirmedPayoutCount ?? payoutCountFromLabel(row.payouts);
  const status = unresolvedEarlierWrite
    ? "unconfirmed"
    : operationIssues.length || sourceNeedsReview
      ? "partial"
      : hasConfirmedFacts && !row.attemptNeedsReview
        ? "processed"
        : row.status;
  const payoutsStatus = payoutIssues.length
    ? "needs_review"
    : row.payoutsStatus === "unavailable"
      ? "unavailable"
      : confirmedPayoutCount != null
        ? "ready"
        : "unavailable";
  const payouts = payoutIssues.length
    ? "Нужна проверка"
    : payoutsStatus === "ready"
      ? confirmedPayoutCount === 0
        ? "0"
        : `${confirmedPayoutCount} записано`
      : "не подтверждены чтением";
  const payoutReadUnavailable = hasConfirmedFacts && payoutsStatus === "unavailable";
  const declinedOperationCount =
    source.money_decisions?.filter(
      (choice) => choice.classification === "unknown" && choice.status === "confirmed",
    ).length ?? 0;
  const summary = unresolvedEarlierWrite
    ? restoredXmlSummary(row)
    : hasConfirmedFacts
      ? `Счёт «${row.accountName ?? "Счёт"}»: позиции ${row.positions}; остаток ${row.endingCash == null ? "не подтверждён" : formatMoney(row.endingCash)}; сделки ${row.trades}; ${payoutIssues.length ? `к решению: ${payoutDecisionCountLabel(payoutIssues.length)}` : `выплаты ${payouts}`}${declinedOperationCount ? `; отклонено операций: ${declinedOperationCount}` : ""}${row.attemptNeedsReview ? "; денежные операции также требуют проверки" : ""}${sourceNeedsReview ? `; замечания источника: ${projectedIssues.length || "требуют проверки"}` : ""}.`
      : restoredXmlSummary(row);
  return {
    ...row,
    details: restoredXmlDetails(row),
    sourceProjectionFingerprint: sourceProjectionFingerprint(source),
    sourceKind: source.kind,
    identityKey:
      row.identityKey ??
      brokerWorkflowIdentityKey({
        intakeId: source.intake_id ?? row.intakeId,
        documentSha256: source.document_sha256,
        filenameDigest: source.filename_digest,
      }),
    documentSha256: source.document_sha256,
    filenameDigest: source.filename_digest,
    ...(source.intake_id == null ? {} : { intakeId: source.intake_id }),
    status: payoutReadUnavailable && !unresolvedEarlierWrite ? "unconfirmed" : status,
    summary,
    ...(projectedIssues.length ? { issues: projectedIssues } : { issues: undefined }),
    operationIssues,
    ...(confirmedPayoutCount == null ? {} : { confirmedPayoutCount }),
    payouts,
    payoutsStatus,
    fundingTransferStatus: fundingIssues.length ? "needs_review" : "none",
    ...(unresolvedEarlierWrite
      ? {}
      : payoutReadUnavailable
        ? { unconfirmed: PAYOUT_READ_UNCONFIRMED_PHASE }
        : { unconfirmed: undefined }),
  };
}

export function markBrokerXmlSourceReadUnavailable(
  row: BrokerWorkflowFileResult,
  detail = "Повторное чтение списка источников не подтвердило актуальность операций.",
): BrokerWorkflowFileResult {
  const payouts = "не подтверждены чтением";
  const payoutStatus = "unavailable" as const;
  const hasConfirmedFacts = row.accountId != null && row.positions != null && row.trades != null;
  const financialPhaseUnconfirmed =
    row.unconfirmed != null && row.unconfirmed !== "списка источников";
  return {
    ...row,
    identityKey: row.identityKey ?? brokerWorkflowIdentityKey(row),
    status: "unconfirmed",
    unconfirmed: row.unconfirmed ?? "списка источников",
    ...(hasConfirmedFacts ? { payouts, payoutsStatus: payoutStatus } : {}),
    summary: financialPhaseUnconfirmed
      ? `${row.summary} ${detail}`
      : hasConfirmedFacts
        ? `${row.confirmed?.length ? `${row.confirmed.join("; ")}. ` : ""}Счёт «${row.accountName ?? "Счёт"}»: позиции ${row.positions}; остаток ${row.endingCash == null ? "не подтверждён" : formatMoney(row.endingCash)}; сделки ${row.trades}; выплаты ${payouts}. ${detail}`
        : `${row.summary} ${detail}`.trim(),
    details: [...new Set([...(row.details ?? []), detail])],
  };
}

export function clearBrokerWorkflowFinancialFacts(
  row: BrokerWorkflowFileResult,
): BrokerWorkflowFileResult {
  return {
    ...row,
    accountId: undefined,
    accountName: undefined,
    positions: undefined,
    trades: undefined,
    endingCash: undefined,
    confirmedPayoutCount: undefined,
    payouts: undefined,
    payoutsStatus: undefined,
    fundingTransferStatus: undefined,
    financialReadbackVerified: undefined,
    confirmed: undefined,
  };
}

const MISSING_XML_READBACK_SUMMARY =
  "Ожидаемая XML-выписка отсутствует в повторном чтении источников; финансовые данные не подтверждены чтением.";

export function markBrokerXmlMissingFromReadback(
  row: BrokerWorkflowFileResult,
): BrokerWorkflowFileResult {
  const cleared = clearBrokerWorkflowFinancialFacts(row);
  return {
    ...cleared,
    status: "unconfirmed",
    unconfirmed: hasUnresolvedFinancialWrite(row) ? row.unconfirmed : "списка источников",
    payouts: "не подтверждены чтением",
    payoutsStatus: "unavailable",
    summary: MISSING_XML_READBACK_SUMMARY,
    details: [...new Set([...(row.details ?? []), MISSING_XML_READBACK_SUMMARY])],
  };
}

type WorkflowIdentity = Pick<
  BrokerWorkflowFileResult,
  "intakeId" | "sourceKind" | "documentSha256" | "filenameDigest"
>;

export function sameWorkflowSource(left: WorkflowIdentity, right: WorkflowIdentity) {
  if (left.intakeId != null && right.intakeId != null) return left.intakeId === right.intakeId;
  if (left.sourceKind && right.sourceKind && left.sourceKind !== right.sourceKind) return false;
  if (left.sourceKind === "investment_pdf" && right.sourceKind === "investment_pdf")
    return left.documentSha256 != null && left.documentSha256 === right.documentSha256;
  return (
    left.documentSha256 != null &&
    left.filenameDigest != null &&
    left.documentSha256 === right.documentSha256 &&
    left.filenameDigest === right.filenameDigest
  );
}

function hasUnresolvedFinancialWrite(row: BrokerWorkflowFileResult) {
  return (
    row.status === "unconfirmed" &&
    row.unconfirmed != null &&
    row.unconfirmed !== "списка источников" &&
    row.unconfirmed !== PAYOUT_READ_UNCONFIRMED_PHASE &&
    row.financialReadbackVerified !== true
  );
}

function isRowPresentOnServer(
  row: BrokerWorkflowFileResult,
  serverPresentXmlIdentityKeys: ReadonlySet<string>,
) {
  if (row.intakeId != null)
    return serverPresentXmlIdentityKeys.has(brokerWorkflowIdentityKey({ intakeId: row.intakeId }));
  if (row.documentSha256 == null || row.filenameDigest == null) return false;
  return serverPresentXmlIdentityKeys.has(
    brokerWorkflowIdentityKey({
      documentSha256: row.documentSha256,
      filenameDigest: row.filenameDigest,
    }),
  );
}

/** Reconcile authoritative saved rows without discarding attempt-only outcomes. */
export function mergeBrokerWorkflowFiles(
  current: BrokerWorkflowFileResult[],
  refreshed: BrokerWorkflowFileResult[],
  serverPresentXmlIdentityKeys: ReadonlySet<string> = new Set(),
): BrokerWorkflowFileResult[] {
  const consumed = new Set<number>();
  const merged = current.flatMap<BrokerWorkflowFileResult>((previous) => {
    if (previous.status === "failed") return [previous];
    const refreshedIndex = refreshed.findIndex(
      (candidate, index) =>
        (!consumed.has(index) || candidate.sourceKind === "investment_pdf") &&
        sameWorkflowSource(previous, candidate),
    );
    if (refreshedIndex < 0) {
      if (previous.sourceKind === "mybroker_xml") {
        if (isRowPresentOnServer(previous, serverPresentXmlIdentityKeys)) return [previous];
        return [markBrokerXmlMissingFromReadback(previous)];
      }
      return previous.status === "unconfirmed" ||
        (previous.uploadIndex != null && previous.intakeId == null)
        ? [previous]
        : [];
    }
    consumed.add(refreshedIndex);
    const next = refreshed[refreshedIndex];
    const updated: BrokerWorkflowFileResult = {
      ...next,
      ...(previous.uploadIndex == null ? {} : { uploadIndex: previous.uploadIndex }),
      identityKey: previous.identityKey ?? next.identityKey,
    };
    if (next.sourceKind === "investment_pdf" && previous.uploadIndex != null) {
      updated.name = previous.name;
      updated.filenameDigest = previous.filenameDigest;
      // A saved PDF alone cannot verify a failed attempt with a different XML set.
      if (
        previous.status === "unconfirmed" ||
        (previous.status === "partial" &&
          !previous.proofIds?.length &&
          previous.investmentProof !== "awaiting_xml")
      )
        return [previous];
      // Broker sources expose the highest proof id for this PDF across its accounts.
      const head = next.proofIds?.[0];
      if (head != null && previous.proofIds?.includes(head)) {
        // The compact GET has counts, but no movement-level review details.
        if (previous.status === "partial" && previous.details?.length) return [previous];
        updated.proofIds = previous.proofIds;
        updated.investmentProof = previous.investmentProof;
        if (previous.investmentProof === "reused") {
          if (next.status === "processed") updated.status = "reused";
          updated.summary = `Использована ранее сохранённая сверка PDF. ${next.summary}`;
        }
      }
    }
    if (
      next.sourceKind === "mybroker_xml" &&
      next.financialReadbackVerified !== true &&
      next.accountId == null &&
      next.positions == null &&
      next.trades == null &&
      next.endingCash == null &&
      next.confirmedPayoutCount == null
    )
      return [clearBrokerWorkflowFinancialFacts(updated)];
    if (hasUnresolvedFinancialWrite(previous)) {
      return [
        {
          ...updated,
          status: "unconfirmed",
          unconfirmed: previous.unconfirmed,
          summary: restoredXmlSummary(previous),
          confirmed: previous.confirmed,
          details: [...new Set([...(restoredXmlDetails(previous) ?? []), ...(next.details ?? [])])],
          financialReadbackVerified: false,
        },
      ];
    }
    if (
      previous.status === "partial" &&
      previous.attemptNeedsReview &&
      previous.sourceProjectionFingerprint != null &&
      previous.sourceProjectionFingerprint === next.sourceProjectionFingerprint
    ) {
      return [
        {
          ...updated,
          status: "partial",
          attemptNeedsReview: true,
          summary: previous.summary,
        },
      ];
    }
    if (previous.unconfirmed === PAYOUT_READ_UNCONFIRMED_PHASE && next.payoutsStatus !== "ready") {
      return [
        {
          ...updated,
          status: "unconfirmed",
          unconfirmed: previous.unconfirmed,
          summary: previous.summary,
        },
      ];
    }
    return [updated];
  });
  refreshed.forEach((row, index) => {
    if (!consumed.has(index)) merged.push(row);
  });
  return merged;
}

export function brokerWorkflowResultsEqual(
  left: BrokerWorkflowResult | null,
  right: BrokerWorkflowResult,
) {
  return left != null && JSON.stringify(left) === JSON.stringify(right);
}
