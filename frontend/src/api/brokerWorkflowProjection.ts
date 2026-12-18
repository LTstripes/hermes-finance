import type { BrokerSource, BrokerSourceOperation } from "./brokerSources";
import { formatMoney } from "../lib/format";

export type BrokerWorkflowFileResult = {
  name: string;
  status: "saved" | "processed" | "partial" | "failed" | "unconfirmed";
  summary: string;
  identityKey?: string;
  uploadIndex?: number;
  documentSha256?: string;
  filenameDigest?: string;
  intakeId?: number;
  confirmed?: string[];
  unconfirmed?: string;
  attemptNeedsReview?: boolean;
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
  const processedCount = files.filter((file) => file.status === "processed").length;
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

export function projectBrokerXmlSourceRow(
  row: BrokerWorkflowFileResult,
  source: BrokerSource,
): BrokerWorkflowFileResult {
  const operationIssues = sourceOperationIssues(source);
  const payoutIssues = operationIssues.filter(
    (operation) => operation.classification === "coupon" || operation.classification === "dividend",
  );
  const fundingIssues = operationIssues.filter((operation) => !payoutIssues.includes(operation));
  const hasConfirmedFacts = row.accountId != null && row.positions != null && row.trades != null;
  const unresolvedEarlierWrite = row.unconfirmed != null && row.unconfirmed !== "списка источников";
  const confirmedPayoutCount = row.confirmedPayoutCount ?? payoutCountFromLabel(row.payouts);
  const status = unresolvedEarlierWrite
    ? "unconfirmed"
    : operationIssues.length
      ? "partial"
      : hasConfirmedFacts && !row.attemptNeedsReview
        ? "processed"
        : row.status;
  const payoutsStatus = payoutIssues.length
    ? "needs_review"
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
    ? row.summary
    : hasConfirmedFacts && row.attemptNeedsReview && operationIssues.length === 0
      ? row.summary
      : hasConfirmedFacts
        ? `Счёт «${row.accountName ?? "Счёт"}»: позиции ${row.positions}; остаток ${row.endingCash == null ? "не подтверждён" : formatMoney(row.endingCash)}; сделки ${row.trades}; ${payoutIssues.length ? `к решению: ${payoutDecisionCountLabel(payoutIssues.length)}` : `выплаты ${payouts}`}${declinedOperationCount ? `; отклонено операций: ${declinedOperationCount}` : ""}${row.attemptNeedsReview ? "; денежные операции также требуют проверки" : ""}.`
        : row.summary;
  return {
    ...row,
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
    operationIssues,
    ...(confirmedPayoutCount == null ? {} : { confirmedPayoutCount }),
    payouts,
    payoutsStatus,
    fundingTransferStatus: fundingIssues.length ? "needs_review" : "none",
    ...(unresolvedEarlierWrite
      ? {}
      : payoutReadUnavailable
        ? { unconfirmed: "выплат" }
        : { unconfirmed: undefined }),
  };
}

export function markBrokerXmlSourceReadUnavailable(
  row: BrokerWorkflowFileResult,
): BrokerWorkflowFileResult {
  if (row.accountId == null || row.positions == null || row.trades == null) return row;
  const payouts = "не подтверждены чтением";
  const payoutStatus = "unavailable" as const;
  const detail = "Повторное чтение списка источников не подтвердило актуальность операций.";
  return {
    ...row,
    identityKey: row.identityKey ?? brokerWorkflowIdentityKey(row),
    status: "unconfirmed",
    unconfirmed: "списка источников",
    payouts,
    payoutsStatus: payoutStatus,
    summary: `${row.confirmed?.length ? `${row.confirmed.join("; ")}. ` : ""}Счёт «${row.accountName ?? "Счёт"}»: позиции ${row.positions}; остаток ${row.endingCash == null ? "не подтверждён" : formatMoney(row.endingCash)}; сделки ${row.trades}; выплаты ${payouts}. ${detail}`,
    details: [...new Set([...(row.details ?? []), detail])],
  };
}
