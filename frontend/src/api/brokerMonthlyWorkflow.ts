import {
  confirmStatementApply,
  type StatementApplyExpectation,
} from "./statementImportVerification";
import {
  brokerWorkflowIdentityKey,
  PAYOUT_READ_UNCONFIRMED_PHASE,
  projectBrokerWorkflowResult,
  projectBrokerXmlSourceRow,
  type BrokerWorkflowFileResult,
  type BrokerWorkflowResult,
} from "./brokerWorkflowProjection";
import { listAccounts } from "./accounts";
import { listBrokerIdentityMappings } from "./brokerIdentityMappings";
import {
  applyBrokerMoney,
  applyStatementMoney,
  type MoneyDecision,
  type MoneyIntent,
  type MoneyPreview,
  type MoneyReadback,
  type BrokerSourceMoneyGuard,
  prepareBrokerMoney,
  previewBrokerMoney,
  previewStatementMoney,
  readBrokerMoney,
} from "./brokerMoney";
import { ownerCashClaimsFor } from "./brokerMoneyClaims";
import {
  applyBrokerMonth,
  type BrokerMonthReadback,
  listBrokerMonths,
  previewBrokerMonth,
  readBrokerMonth,
} from "./brokerMonths";
import {
  type BrokerSource,
  type BrokerSourceOperation,
  brokerFileIdentity,
  readBrokerSources,
  saveInvestmentProofDisplayName,
} from "./brokerSources";
import { listCashBalances } from "./cash";
import { ApiClientError } from "./client";
import { listInstruments } from "./instruments";
import { listInvestmentFlows } from "./investmentFlows";
import { formatMoney } from "../lib/format";
import {
  confirmInvestmentReport,
  getInvestmentProofRequest,
  getInvestmentReports,
  type InvestmentProofAck,
  previewSourceReports,
} from "./sourceReportPreview";
import {
  applyStatement,
  inspectStatement,
  prepareStatement,
  type StatementMapping,
} from "./statementImport";
import type { ReportingMonth } from "./types";

export type { BrokerWorkflowFileResult, BrokerWorkflowResult } from "./brokerWorkflowProjection";

export function payoutCountLabel(count: number): string {
  return count === 0 ? "0" : `${count} записано`;
}

export function splitBrokerOperationIssues(issues: readonly BrokerSourceOperation[]) {
  const payoutIssues = issues.filter(
    (operation) => operation.classification === "coupon" || operation.classification === "dividend",
  );
  return {
    payoutIssues,
    fundingTransferIssues: issues.filter((operation) => !payoutIssues.includes(operation)),
  };
}

class UnconfirmedWriteError extends Error {
  constructor(
    readonly phase: string,
    message: string,
  ) {
    super(message);
  }
}

export function accountFor(
  source: BrokerSource,
  mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>>,
  accounts: Awaited<ReturnType<typeof listAccounts>>,
) {
  if (source.account_id != null)
    return (
      accounts.find(
        (account) =>
          account.id === source.account_id &&
          account.status === "active" &&
          ["brokerage", "iis"].includes(account.account_type),
      ) ?? null
    );
  const identities = [
    ...new Set([source.filename_account, ...source.source_accounts].filter(Boolean)),
  ] as string[];
  if (!identities.length) return null;
  const evidence = identities.map((identity) =>
    accountEvidenceForIdentity(identity, mappings, accounts),
  );
  if (evidence.some((item) => item.state === "ambiguous")) return null;
  const knownTargets = new Set(
    evidence.flatMap((item) => (item.state === "matched" ? [item.account.id] : [])),
  );
  if (knownTargets.size !== 1) return null;
  return (
    accounts.find(
      (account) =>
        account.id === [...knownTargets][0] &&
        account.status === "active" &&
        ["brokerage", "iis"].includes(account.account_type),
    ) ?? null
  );
}

function accountEvidenceForIdentity(
  identity: string,
  mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>>,
  accounts: Awaited<ReturnType<typeof listAccounts>>,
) {
  const mapped = mappings.filter(
    (row) =>
      row.status === "effective" &&
      row.subject_kind === "account" &&
      row.provider_identity === identity,
  );
  const byCode = accounts.filter((account) => account.external_code?.trim() === identity);
  const targetIds = new Set([
    ...mapped.map((row) => row.hermes_target_id),
    ...byCode.map((account) => account.id),
  ]);
  if (!targetIds.size) return { state: "missing" } as const;
  if (targetIds.size !== 1) return { state: "ambiguous" } as const;
  const account = accounts.find(
    (item) =>
      item.id === [...targetIds][0] &&
      item.status === "active" &&
      ["brokerage", "iis"].includes(item.account_type),
  );
  return account ? ({ state: "matched", account } as const) : ({ state: "ambiguous" } as const);
}

function uniqueAccountTarget(
  identity: string,
  mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>>,
  accounts: Awaited<ReturnType<typeof listAccounts>>,
) {
  const evidence = accountEvidenceForIdentity(identity, mappings, accounts);
  return evidence.state === "matched" ? evidence.account : null;
}

function usableMonthPreview(
  preview: Awaited<ReturnType<typeof previewBrokerMonth>>,
  accountId: number,
  mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>>,
  expectedIdentities: string[],
) {
  const aliasesMatchSource =
    preview.account_aliases.length === expectedIdentities.length &&
    new Set(preview.account_aliases.map((binding) => binding.identity)).size ===
      expectedIdentities.length &&
    expectedIdentities.every((identity) =>
      preview.account_aliases.some((binding) => binding.identity === identity),
    );
  const aliasesResolved =
    preview.account_aliases.length > 0 &&
    preview.account_aliases.every(
      (binding) =>
        binding.hermes_id === accountId &&
        (binding.action === "stage_create"
          ? binding.mapping_id === null
          : mappings.some(
              (mapping) =>
                mapping.mapping_id === binding.mapping_id &&
                mapping.provider_identity === binding.identity &&
                mapping.hermes_target_id === binding.hermes_id &&
                mapping.status === "effective",
            )),
    );
  const instrumentsResolved =
    preview.identity?.instruments.every(
      (instrument) =>
        instrument.hermes_id !== null &&
        instrument.evidence_gaps.length === 0 &&
        instrument.action === "reuse",
    ) === true;
  const onlyUnsupportedMoney =
    preview.exceptions.length > 0 &&
    preview.exceptions.every((code) => code === "money_semantics_unsupported");
  return (
    preview.can_apply &&
    (preview.bookkeeping_ready || onlyUnsupportedMoney) &&
    !preview.conflicts.length &&
    preview.cash_reconciliation == null &&
    !preview.exceptions.some((code) => code !== "money_semantics_unsupported") &&
    aliasesMatchSource &&
    aliasesResolved &&
    instrumentsResolved
  );
}

function amountKopecks(value: string | null | undefined): number | null {
  const match = value?.trim().match(/^(-?)(\d+)(?:\.(\d{1,2}))?$/);
  if (!match) return null;
  const magnitude = BigInt(match[2]) * 100n + BigInt((match[3] ?? "").padEnd(2, "0"));
  const signed = match[1] === "-" ? -magnitude : magnitude;
  const result = Number(signed);
  return Number.isSafeInteger(result) ? result : null;
}

function exactExistingPayout(row: Awaited<ReturnType<typeof prepareStatement>>["rows"][number]) {
  if (row.candidates.length !== 1) return null;
  const candidate = row.candidates[0];
  const net = amountKopecks(row.net_amount);
  const gross = row.gross_amount == null ? null : amountKopecks(row.gross_amount);
  const tax = row.tax_amount == null ? null : amountKopecks(row.tax_amount);
  if (
    net == null ||
    candidate.net_amount_kopecks !== net ||
    candidate.currency !== row.net_currency ||
    (row.gross_currency != null && candidate.currency !== row.gross_currency) ||
    (gross !== null && candidate.gross_amount_kopecks !== gross) ||
    (row.tax_available !== false && tax !== null && candidate.tax_amount_kopecks !== tax) ||
    (row.tax_available === false && candidate.tax_amount_kopecks != null) ||
    (candidate.commission_amount_kopecks != null && candidate.commission_amount_kopecks !== 0)
  )
    return null;
  return candidate;
}

async function resolveIncomePdf(
  file: File,
  source: BrokerSource,
  month: Pick<ReportingMonth, "id" | "year" | "month">,
  mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>>,
  accounts: Awaited<ReturnType<typeof listAccounts>>,
  acceptedAliases: Map<string, number>,
  acceptedXmlAccounts: Set<number>,
  payoutRefreshAccounts: Set<number>,
) {
  if (!acceptedXmlAccounts.size)
    throw new Error("для депозитарных выплат нужен принятый XML за выбранный месяц");
  const inspected = await inspectStatement(file);
  if (inspected.status !== "applicable" || !inspected.rows.length)
    throw new Error("депозитарный отчёт не содержит применимых строк");
  const refs = [
    ...new Set(inspected.rows.map((row) => row.provider_account_ref).filter(Boolean)),
  ] as string[];
  const accountMappings = refs.map((ref) => {
    const acceptedTarget = acceptedAliases.get(ref);
    const account = acceptedTarget
      ? (accounts.find(
          (item) =>
            item.id === acceptedTarget &&
            item.status === "active" &&
            ["brokerage", "iis"].includes(item.account_type),
        ) ?? null)
      : uniqueAccountTarget(ref, mappings, accounts);
    if (!account) throw new Error("счёт депозитарного отчёта не определён однозначно");
    return { provider_account_ref: ref, hermes_account_id: account.id };
  });
  const xmlMatchesEveryPdfAccount = accountMappings.every((item) =>
    acceptedXmlAccounts.has(item.hermes_account_id),
  );
  if (
    source.state === "financial_data_accepted" &&
    source.row_count != null &&
    source.accepted_count === source.row_count
  )
    return {
      applied: source.accepted_count,
      partial: !xmlMatchesEveryPdfAccount,
      dependencyVerified: xmlMatchesEveryPdfAccount,
    };
  const instruments = await listInstruments({ active: true });
  const isins = [...new Set(inspected.rows.map((row) => row.isin).filter(Boolean))] as string[];
  const instrumentMappings = isins.map((isin) => {
    const matches = instruments.filter(
      (instrument) => instrument.isin?.trim().toUpperCase() === isin.trim().toUpperCase(),
    );
    if (matches.length !== 1) throw new Error(`бумага ${isin} не найдена в каталоге однозначно`);
    return { isin, hermes_instrument_id: matches[0].id };
  });
  const mapping: StatementMapping = {
    account_mappings: accountMappings,
    instrument_mappings: instrumentMappings,
  };
  const targetMonth = `${month.year}-${String(month.month).padStart(2, "0")}-01`;
  const preparation = await prepareStatement(file, mapping, undefined, targetMonth);
  const safeRows = preparation.rows
    .map((row, index) => ({ row, index }))
    .filter(
      ({ row }) =>
        row.status === "matched" &&
        row.duplicate_class == null &&
        (row.candidates.length === 0 || exactExistingPayout(row) !== null) &&
        row.event_date?.slice(0, 7) === targetMonth.slice(0, 7) &&
        row.natural_identity &&
        row.material_fingerprint &&
        row.expected_hermes_account_id != null &&
        acceptedXmlAccounts.has(row.expected_hermes_account_id) &&
        row.expected_hermes_instrument_id != null,
    );
  if (!safeRows.length) throw new Error("нет новых однозначных выплат для записи");
  const selections = safeRows.map(({ row }) => {
    const existing = exactExistingPayout(row);
    return {
      natural_identity: row.natural_identity,
      material_fingerprint: row.material_fingerprint,
      expected_hermes_account_id: row.expected_hermes_account_id,
      expected_hermes_instrument_id: row.expected_hermes_instrument_id,
      expected_candidate_ids: row.expected_candidate_ids,
      ...(existing
        ? { action: "link_existing", existing_cash_flow_id: existing.investment_cash_flow_id }
        : {}),
    };
  });
  const expectations: StatementApplyExpectation[] = safeRows.map(({ row }) => ({
    natural_identity: row.natural_identity,
    material_fingerprint: row.material_fingerprint,
    expected_hermes_account_id: row.expected_hermes_account_id,
    expected_hermes_instrument_id: row.expected_hermes_instrument_id,
  }));
  let applied: Awaited<ReturnType<typeof applyStatement>>;
  // The writer may complete before its independent confirmation rejects. Keep
  // every XML account whose payout facts may have changed in the final readback.
  for (const { row } of safeRows) {
    if (row.expected_hermes_account_id != null)
      payoutRefreshAccounts.add(row.expected_hermes_account_id);
  }
  try {
    applied = await applyStatement(file, mapping, selections, preparation.document_sha256);
  } catch {
    // This legacy endpoint has no request-id reader. The source journal's exact
    // descriptor/fingerprint and active flow links are the independent recovery
    // contract; only a complete exact acceptance can resolve a lost ACK.
    let refreshed: Awaited<ReturnType<typeof readBrokerSources>>;
    try {
      refreshed = await readBrokerSources(month.id);
    } catch {
      throw new UnconfirmedWriteError(
        "депозитарного PDF",
        "Запись не подтверждена точным чтением; повторная отправка не выполнялась.",
      );
    }
    const accepted = refreshed.items.find(
      (item) =>
        item.kind === "income_pdf" &&
        item.document_sha256 === source.document_sha256 &&
        item.filename_digest === source.filename_digest &&
        item.state === "financial_data_accepted" &&
        item.row_count != null &&
        item.accepted_count === item.row_count,
    );
    if (accepted)
      return {
        applied: accepted.accepted_count ?? 0,
        partial: false,
        dependencyVerified: xmlMatchesEveryPdfAccount,
      };
    throw new UnconfirmedWriteError(
      "депозитарного PDF",
      "Запись не подтверждена точным чтением; повторная отправка не выполнялась.",
    );
  }
  if (
    !applied.success ||
    applied.selected_count !== safeRows.length ||
    applied.items.length !== safeRows.length
  )
    throw new Error(applied.message ?? "Сервис не подтвердил весь однозначный набор выплат");
  try {
    await confirmStatementApply(month.id, {
      submittedCount: safeRows.length,
      selectedCount: applied.selected_count,
      items: applied.items,
      expectations,
    });
  } catch {
    throw new UnconfirmedWriteError(
      "депозитарного PDF",
      "Ответ на сохранение получен, но независимое чтение выплат не подтвердило результат.",
    );
  }
  return {
    applied: safeRows.length,
    partial: safeRows.length !== preparation.rows.length,
    dependencyVerified: xmlMatchesEveryPdfAccount,
  };
}

function validateMonthReadback(
  read: BrokerMonthReadback,
  monthId: number,
  accountId: number,
  digest: string,
  requestId?: string,
) {
  if (
    read.contract_version !== "broker_month_v1" ||
    read.reporting_month_id !== monthId ||
    read.account_id !== accountId ||
    (requestId !== undefined && read.request_id !== requestId) ||
    read.status !== "draft" ||
    read.accepted.document?.document_sha256 !== digest
  )
    throw new Error("Не удалось подтвердить выписку, счёт или открытый месяц повторным чтением.");
}

async function applyStatementEvidence(file: File, base: BrokerMonthReadback) {
  let plan: Awaited<ReturnType<typeof previewStatementMoney>>;
  try {
    plan = await previewStatementMoney(file, base.request_id);
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 422) {
      const marker = `${error.code}:${error.message}`;
      if (marker.includes("statement_trade_or_ignored_money_required")) {
        return { read: null, needsReview: false };
      }
      if (marker.includes("statement_trade_evidence_review_required")) {
        return { read: null, needsReview: true };
      }
    }
    throw error;
  }
  if (!plan.can_apply) return { read: null, needsReview: true };
  if (
    plan.intent.reporting_month_id !== base.reporting_month_id ||
    plan.intent.account_id !== base.account_id ||
    plan.intent.base_request_id !== base.request_id
  )
    throw new Error("Предварительный расчёт относится к другой выписке.");
  if (plan.existing_request_id) {
    // The server returns an existing receipt only after it has re-evaluated the
    // exact source and confirmed that the canonical proof is still current.
    // Its digest is the original accepted projection; a regenerated no-op
    // Preview can have a different digest after the operation became effective.
    // Reconcile that receipt by identity and exact readback instead of treating
    // the harmless digest change as a failed import (or replaying Apply).
    const existing = await readBrokerMoney(plan.existing_request_id);
    const currentTargets = existing.current_targets;
    const currentTargetsByKey = new Map<string, (typeof existing.targets)[number]>();
    let duplicateCurrentTarget = false;
    for (const target of currentTargets ?? []) {
      const key = `${target.role}:${target.target_id}`;
      if (currentTargetsByKey.has(key)) duplicateCurrentTarget = true;
      currentTargetsByKey.set(key, target);
    }
    if (
      existing.request_id !== plan.existing_request_id ||
      existing.base_request_id !== base.request_id ||
      existing.account_id !== base.account_id ||
      existing.reporting_month_id !== base.reporting_month_id ||
      !/^[0-9a-f]{64}$/.test(existing.confirmation_digest) ||
      existing.targets.some((target) => !target.effective || target.exceptions.length > 0) ||
      !currentTargets ||
      currentTargets.length < existing.targets.length ||
      duplicateCurrentTarget ||
      existing.targets.some((target) => {
        const current = currentTargetsByKey.get(`${target.role}:${target.target_id}`);
        return !current?.effective || current.exceptions.length > 0;
      })
    )
      throw new UnconfirmedWriteError(
        "Денежные операции",
        "Сохранённая операция найдена, но её текущий финансовый результат не подтвердился.",
      );
    return { read: existing, needsReview: false };
  }
  const requestId = plan.existing_request_id ?? crypto.randomUUID().replaceAll("-", "");
  let accepted: Awaited<ReturnType<typeof applyStatementMoney>> | null = null;
  let applyError: unknown = null;
  if (!plan.existing_request_id) {
    try {
      accepted = await applyStatementMoney(
        file,
        base.request_id,
        plan.confirmation_digest,
        requestId,
      );
    } catch (error) {
      applyError = error;
    }
  }
  if (
    accepted &&
    (accepted.request_id !== requestId ||
      accepted.confirmation_digest !== plan.confirmation_digest ||
      accepted.base_request_id !== base.request_id ||
      accepted.account_id !== base.account_id ||
      accepted.reporting_month_id !== base.reporting_month_id)
  )
    throw new UnconfirmedWriteError(
      "Денежные операции",
      "Сервис вернул другой результат денежных операций; точное подтверждение отсутствует.",
    );
  let read: Awaited<ReturnType<typeof readBrokerMoney>>;
  try {
    read = await readBrokerMoney(requestId);
  } catch {
    throw new UnconfirmedWriteError(
      "Денежные операции",
      applyError
        ? "Запись денежных операций не подтверждена точным чтением; повторная отправка не выполнялась."
        : "Чтение не подтвердило денежные операции; повторная отправка не выполнялась.",
    );
  }
  if (
    read.request_id !== requestId ||
    read.confirmation_digest !== plan.confirmation_digest ||
    (accepted !== null && read.confirmation_digest !== accepted.confirmation_digest) ||
    read.base_request_id !== base.request_id ||
    read.account_id !== base.account_id ||
    read.reporting_month_id !== base.reporting_month_id
  )
    throw new UnconfirmedWriteError(
      "Денежные операции",
      "Повторное чтение не подтвердило точное принятие денежных операций; повторная запись не выполнялась.",
    );
  return { read, needsReview: false };
}

function moneyOccurrenceKey(row: { import_id: number; section: string; ordinal: number }) {
  return `${row.import_id}:${row.section}:${row.ordinal}`;
}

function exactOccurrenceSet(expected: string[], actual: string[]) {
  if (!expected.length || expected.length !== actual.length) return false;
  const expectedSet = new Set(expected);
  const actualSet = new Set(actual);
  return (
    expectedSet.size === expected.length &&
    actualSet.size === actual.length &&
    expectedSet.size === actualSet.size &&
    [...expectedSet].every((key) => actualSet.has(key))
  );
}

function preparedMoneyReadbackIsCurrent(
  read: MoneyReadback,
  requestId: string,
  intent: Awaited<ReturnType<typeof prepareBrokerMoney>>["intent"],
  expectedOccurrenceKeys: string[],
) {
  const proof = read.accepted as {
    occurrences?: { import_id: number; section: string; ordinal: number }[];
  };
  const actualOccurrenceKeys = (proof.occurrences ?? []).map(moneyOccurrenceKey);
  const currentTargets = read.current_targets;
  if (
    read.contract_version !== "broker_money_v2" ||
    read.request_id !== requestId ||
    read.base_request_id !== intent.base_request_id ||
    read.account_id !== intent.account_id ||
    read.reporting_month_id !== intent.reporting_month_id ||
    !/^[0-9a-f]{64}$/.test(read.confirmation_digest) ||
    !exactOccurrenceSet(expectedOccurrenceKeys, actualOccurrenceKeys) ||
    !read.targets.length ||
    read.targets.some((target) => !target.effective || target.exceptions.length > 0) ||
    !currentTargets
  )
    return false;

  const currentByKey = new Map<string, (typeof read.targets)[number]>();
  for (const target of currentTargets) {
    const key = `${target.role}:${target.target_id}`;
    if (currentByKey.has(key)) return false;
    currentByKey.set(key, target);
  }
  return read.targets.every((target) => {
    const current = currentByKey.get(`${target.role}:${target.target_id}`);
    return current?.effective === true && current.exceptions.length === 0;
  });
}

async function moneyRequestId(
  file: File,
  intent: Awaited<ReturnType<typeof prepareBrokerMoney>>["intent"],
  preview: MoneyPreview,
  sourceGuard?: BrokerSourceMoneyGuard,
) {
  const identity = await brokerFileIdentity(file);
  const decisions = preview.decisions
    .map(({ decision, occurrences, funding_source }) => ({
      role: decision.role,
      occurrences: occurrences.map(moneyOccurrenceKey).sort(),
      instrument_id: decision.instrument_id ?? null,
      trade_id: decision.trade_id ?? null,
      funding_source: funding_source?.last_four ?? null,
    }))
    .sort((left, right) => JSON.stringify(left).localeCompare(JSON.stringify(right)));
  const material = JSON.stringify({
    contract_version: intent.contract_version,
    base_request_id: intent.base_request_id,
    reporting_month_id: intent.reporting_month_id,
    account_id: intent.account_id,
    document_sha256: identity.document_sha256,
    filename_digest: identity.filename_digest,
    decisions,
    ...(sourceGuard ? { source_guard: sourceGuard } : {}),
  });
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(material));
  return [...new Uint8Array(bytes)].map((value) => value.toString(16).padStart(2, "0")).join("");
}

async function applyPreparedMoney(
  file: File,
  intent: Awaited<ReturnType<typeof prepareBrokerMoney>>["intent"],
  preview: MoneyPreview,
  sourceGuard?: BrokerSourceMoneyGuard,
  requestIdOverride?: string,
) {
  if (!intent.money_decisions.length) return null;
  if (!preview.can_apply)
    throw new Error("Подготовленные денежные операции не прошли повторную проверку.");
  const expectedOccurrences = preview.decisions.flatMap((decision) => decision.occurrences);
  const expectedOccurrenceKeys = expectedOccurrences.map(moneyOccurrenceKey);
  if (
    !exactOccurrenceSet(
      expectedOccurrenceKeys,
      intent.money_decisions.map((decision) => moneyOccurrenceKey(decision.seed)),
    )
  )
    throw new Error("Предварительный расчёт не подтвердил точный набор подготовленных строк.");
  const requestId = requestIdOverride ?? (await moneyRequestId(file, intent, preview, sourceGuard));
  let prior: MoneyReadback | null = null;
  try {
    prior = await readBrokerMoney(requestId);
  } catch (error) {
    if (!(error instanceof ApiClientError) || error.status !== 404)
      throw new UnconfirmedWriteError(
        "Денежные операции",
        "Перед записью не удалось проверить, сохранялась ли эта операция раньше.",
      );
  }
  if (prior) {
    if (!preparedMoneyReadbackIsCurrent(prior, requestId, intent, expectedOccurrenceKeys))
      throw new UnconfirmedWriteError(
        "Денежные операции",
        "Сохранённая операция найдена, но её текущий финансовый результат не подтвердился.",
      );
    return prior;
  }
  let accepted: MoneyReadback | null = null;
  let applyError: unknown = null;
  try {
    accepted = await applyBrokerMoney(
      [file],
      intent,
      preview.confirmation_digest,
      requestId,
      sourceGuard,
    );
  } catch (error) {
    applyError = error;
  }
  if (
    sourceGuard &&
    applyError instanceof ApiClientError &&
    `${applyError.code}:${applyError.message}`.includes("broker_source_funding_occurrence_stale")
  )
    throw new Error(
      "Строка пополнения была снята с рассмотрения или изменилась. Перечитай выписку; запись не выполнена.",
    );
  if (
    sourceGuard &&
    applyError instanceof ApiClientError &&
    `${applyError.code}:${applyError.message}`.includes("broker_source_payout_occurrence_stale")
  )
    throw new Error(
      "Решение по выплате изменилось или строка снята с рассмотрения. Перечитай выписку; запись не выполнена.",
    );
  if (
    sourceGuard?.expected_instrument_id !== undefined &&
    applyError instanceof ApiClientError &&
    `${applyError.code}:${applyError.message}`.includes("broker_source_payout_instrument_mismatch")
  )
    throw new Error(
      "Связь выплаты с бумагой изменилась. Перечитай выписку и выбери бумагу заново.",
    );
  if (
    accepted &&
    (accepted.request_id !== requestId ||
      accepted.confirmation_digest !== preview.confirmation_digest ||
      accepted.base_request_id !== intent.base_request_id ||
      accepted.account_id !== intent.account_id ||
      accepted.reporting_month_id !== intent.reporting_month_id)
  )
    throw new UnconfirmedWriteError(
      "Денежные операции",
      "Сервер вернул другой результат денежных операций; точное подтверждение отсутствует.",
    );
  let read: MoneyReadback;
  try {
    read = await readBrokerMoney(requestId);
  } catch {
    throw new UnconfirmedWriteError(
      "Денежные операции",
      applyError
        ? "Запись денежных операций не подтверждена точным чтением; повторной отправки не было."
        : "Повторное чтение не подтвердило денежные операции; повторной записи не было.",
    );
  }
  if (
    !preparedMoneyReadbackIsCurrent(read, requestId, intent, expectedOccurrenceKeys) ||
    read.confirmation_digest !== preview.confirmation_digest ||
    read.base_request_id !== intent.base_request_id ||
    read.account_id !== intent.account_id ||
    read.reporting_month_id !== intent.reporting_month_id
  )
    throw new UnconfirmedWriteError(
      "Денежные операции",
      "Повторное чтение не подтвердило точную запись подготовленных денежных операций.",
    );
  return read;
}

async function applyRecognizedMoney(file: File, base: BrokerMonthReadback) {
  const statement = await applyStatementEvidence(file, base);
  const preparation = await prepareBrokerMoney(file, {
    contract_version: "broker_money_v2",
    base_request_id: base.request_id,
    reporting_month_id: base.reporting_month_id,
    account_id: base.account_id,
    money_decisions: [],
  });
  if (
    preparation.intent.reporting_month_id !== base.reporting_month_id ||
    preparation.intent.account_id !== base.account_id ||
    preparation.intent.base_request_id !== base.request_id
  )
    throw new Error("Подготовка денежных операций относится к другой выписке.");
  const preparedRows = preparation.rows.filter((row) => row.status === "prepared");
  const unresolvedRows = preparation.rows.filter((row) => row.status !== "prepared");
  const moneyRead = preparedRows.length
    ? await applyPreparedMoney(file, preparation.intent, preparation.preview)
    : null;
  return {
    statementRead: statement.read,
    statementNeedsReview: statement.needsReview,
    moneyRead,
    preparedRows,
    unresolvedRows,
  };
}

export async function acceptBrokerSourceOperation(
  monthId: number,
  source: BrokerSource,
  operation: BrokerSourceOperation,
  file: File,
  expectedInstrumentId?: number,
) {
  if (operation.action !== "accept")
    throw new Error(operation.reason || "Сначала исправь сопоставление операции.");
  const identity = await brokerFileIdentity(file);
  if (
    identity.document_sha256 !== source.document_sha256 ||
    identity.filename_digest !== source.filename_digest
  )
    throw new Error("Выбран другой файл. Для принятия выбери тот же XML с тем же именем.");
  const account = operation.account_id;
  if (account === null) throw new Error("Сначала сопоставь счёт выписки со счётом месяца.");
  const base = (await listBrokerMonths(monthId)).find(
    (candidate) =>
      candidate.account_id === account &&
      candidate.accepted.document?.document_sha256 === source.document_sha256,
  );
  if (!base) throw new Error("Сначала прими XML в месяц и перечитай сохранённые позиции.");
  validateMonthReadback(base, monthId, account, source.document_sha256);
  const exactBase = await readBrokerMonth(base.request_id);
  validateMonthReadback(exactBase, monthId, account, source.document_sha256, base.request_id);
  const preparation = await prepareBrokerMoney(file, {
    contract_version: "broker_money_v2",
    base_request_id: exactBase.request_id,
    reporting_month_id: monthId,
    account_id: account,
    money_decisions: [],
  });
  const preparedRow = preparation.rows.find(
    (row) =>
      row.occurrence.import_id === operation.occurrence.import_id &&
      row.occurrence.ordinal === operation.occurrence.ordinal,
  );
  if (preparedRow?.status !== "prepared")
    throw new Error(operation.reason || "Операция требует сопоставления перед записью.");
  const decision = preparation.intent.money_decisions.find(
    (row) =>
      row.seed.import_id === operation.occurrence.import_id &&
      row.seed.ordinal === operation.occurrence.ordinal,
  );
  if (!decision) throw new Error("Для этой строки не найдено безопасное решение.");
  const intent = { ...preparation.intent, money_decisions: [decision] };
  if (operation.classification === "coupon" || operation.classification === "dividend")
    expectedInstrumentId ??= operation.instrument_id ?? undefined;
  const preview = await previewBrokerMoney([file], intent);
  if (
    preview.reporting_month_id !== monthId ||
    preview.account_id !== account ||
    preview.base_request_id !== exactBase.request_id ||
    !preview.can_apply ||
    !preview.decisions.some((row) =>
      row.occurrences.some(
        (occurrence) =>
          occurrence.import_id === operation.occurrence.import_id &&
          occurrence.ordinal === operation.occurrence.ordinal,
      ),
    )
  )
    throw new Error("Операция изменилась или требует проверки; запись не выполнена.");
  if (operation.classification === "coupon" || operation.classification === "dividend") {
    if (source.intake_id === null)
      throw new Error("Не найдена сохранённая строка выплаты. Перечитай выписку.");
    return applyPreparedMoney(file, intent, preview, {
      intake_id: source.intake_id,
      import_id: operation.occurrence.import_id,
      ordinal: operation.occurrence.ordinal,
      ...(expectedInstrumentId !== undefined
        ? { expected_instrument_id: expectedInstrumentId }
        : {}),
    });
  }
  return applyPreparedMoney(file, intent, preview);
}

export type BrokerSourceFundingReview = {
  monthId: number;
  intakeId: number;
  sourceDocumentSha256: string;
  file: File;
  operation: BrokerSourceOperation;
  baseRequestId: string;
  intent: MoneyIntent;
  decision: MoneyDecision;
  proposed: MoneyPreview["decisions"][number];
};

export type BrokerSourceFundingAttestation = {
  externalSourceConfirmed: boolean;
  debitAccountConfirmed: boolean;
  postingDateConfirmed: boolean;
  amountDirectionConfirmed: boolean;
};

export type BrokerSourceFundingResult =
  | { status: "confirmation_required"; review: BrokerSourceFundingReview }
  | { status: "applied"; readback: MoneyReadback | null };

export async function acceptBrokerSourceFunding(
  monthId: number,
  source: BrokerSource,
  operation: BrokerSourceOperation,
  file: File,
): Promise<BrokerSourceFundingResult> {
  if (operation.action !== "review" || operation.classification !== "external_deposit")
    throw new Error(operation.reason || "Эта строка не подтверждена как внешнее пополнение.");
  const sourceIntakeId = source.intake_id;
  if (sourceIntakeId === null)
    throw new Error("Не найден сохранённый источник этой строки; перечитай выписку.");
  const identity = await brokerFileIdentity(file);
  if (
    identity.document_sha256 !== source.document_sha256 ||
    identity.filename_digest !== source.filename_digest
  )
    throw new Error("Выбран другой файл. Для принятия выбери тот же XML с тем же именем.");
  const account = operation.account_id;
  if (account === null) throw new Error("Сначала сопоставь счёт выписки со счётом месяца.");
  const base = (await listBrokerMonths(monthId)).find(
    (candidate) =>
      candidate.account_id === account &&
      candidate.accepted.document?.document_sha256 === source.document_sha256,
  );
  if (!base) throw new Error("Сначала прими XML в месяц и перечитай сохранённые позиции.");
  validateMonthReadback(base, monthId, account, source.document_sha256);
  const exactBase = await readBrokerMonth(base.request_id);
  validateMonthReadback(exactBase, monthId, account, source.document_sha256, base.request_id);
  const preparation = await prepareBrokerMoney(file, {
    contract_version: "broker_money_v2",
    base_request_id: exactBase.request_id,
    reporting_month_id: monthId,
    account_id: account,
    money_decisions: [],
  });
  if (
    preparation.intent.reporting_month_id !== monthId ||
    preparation.intent.account_id !== account ||
    preparation.intent.base_request_id !== exactBase.request_id
  )
    throw new Error("Подготовка пополнения относится к другой выписке.");
  const row = preparation.rows.find(
    (candidate) =>
      moneyOccurrenceKey(candidate.occurrence) === moneyOccurrenceKey(operation.occurrence),
  );
  if (row?.classification !== "external_deposit")
    throw new Error("В подготовленной выписке не найдена эта строка внешнего пополнения.");

  const decision: MoneyDecision = { role: "account_funding", seed: operation.occurrence };
  const initialIntent: MoneyIntent = { ...preparation.intent, money_decisions: [decision] };
  const initial = await previewBrokerMoney([file], initialIntent);
  if (
    initial.reporting_month_id !== monthId ||
    initial.account_id !== account ||
    initial.base_request_id !== exactBase.request_id
  )
    throw new Error("Предварительная проверка пополнения относится к другой выписке.");
  const proposed = initial.decisions.find(
    (candidate) =>
      candidate.decision.role === "account_funding" &&
      candidate.occurrences.some(
        (occurrence) => moneyOccurrenceKey(occurrence) === moneyOccurrenceKey(operation.occurrence),
      ),
  );
  if (
    !proposed ||
    !exactOccurrenceSet(proposed.occurrences.map(moneyOccurrenceKey), [
      moneyOccurrenceKey(operation.occurrence),
    ]) ||
    initial.decisions.length !== 1
  )
    throw new Error("Не удалось подтвердить точную строку и границу внешнего пополнения.");

  const blockers = [...new Set([...(initial.blockers ?? []), ...(proposed.blockers ?? [])])];

  if (proposed.funding_source_automatic !== true) {
    if (initial.can_apply || blockers.length !== 1 || blockers[0] !== "owner_cash_claims_missing") {
      if (blockers.includes("tracked_funding_source_requires_transfer"))
        throw new Error(
          "В выписке указан счёт, уже учтённый в Hermes. Такой перевод нельзя записать как внешнее пополнение; разбери операцию вручную.",
        );
      throw new Error(
        `Для этой строки есть дополнительные ограничения${
          blockers.length ? `: ${blockers.join(", ")}` : ""
        }. Запись как внешнего пополнения остановлена; разбери операцию вручную.`,
      );
    }
    if (
      !proposed.h2_plan?.source_set_fingerprint ||
      !proposed.h2_plan.review_context_digest ||
      !proposed.owner_flow_intent
    )
      throw new Error("Не удалось подтвердить точную строку и границу внешнего пополнения.");
    return {
      status: "confirmation_required",
      review: {
        monthId,
        intakeId: sourceIntakeId,
        sourceDocumentSha256: source.document_sha256,
        file,
        operation,
        baseRequestId: exactBase.request_id,
        intent: initialIntent,
        decision,
        proposed,
      },
    };
  }
  if (!initial.can_apply)
    throw new Error("Пополнение изменилось или требует проверки; запись не выполнена.");
  return {
    status: "applied",
    readback: await applyPreparedMoney(file, initialIntent, initial, {
      intake_id: sourceIntakeId,
      import_id: operation.occurrence.import_id,
      ordinal: operation.occurrence.ordinal,
    }),
  };
}

export async function confirmBrokerSourceFunding(
  review: BrokerSourceFundingReview,
  attestation: BrokerSourceFundingAttestation,
  attemptRequestId = crypto.randomUUID().replaceAll("-", ""),
): Promise<MoneyReadback | null> {
  const {
    monthId,
    intakeId,
    sourceDocumentSha256,
    file,
    operation,
    baseRequestId,
    intent,
    decision,
    proposed,
  } = review;
  if (
    !attestation.externalSourceConfirmed ||
    !attestation.debitAccountConfirmed ||
    !attestation.postingDateConfirmed ||
    !attestation.amountDirectionConfirmed
  )
    throw new Error("Подтверди источник, дату зачисления и сумму с направлением операции.");
  if (
    proposed.funding_source_automatic ||
    !proposed.h2_plan?.source_set_fingerprint ||
    !proposed.h2_plan.review_context_digest ||
    !proposed.owner_flow_intent
  )
    throw new Error("Подтверждение внешнего источника недоступно для этой строки.");
  const occurrenceKey = moneyOccurrenceKey(operation.occurrence);
  let prior: MoneyReadback | null = null;
  try {
    prior = await readBrokerMoney(attemptRequestId);
  } catch (error) {
    if (!(error instanceof ApiClientError) || error.status !== 404)
      throw new UnconfirmedWriteError(
        "Денежные операции",
        "Не удалось проверить по request ID, сохранилась ли ранее начатая операция.",
      );
  }
  if (prior) {
    if (!preparedMoneyReadbackIsCurrent(prior, attemptRequestId, intent, [occurrenceKey]))
      throw new UnconfirmedWriteError(
        "Денежные операции",
        "Найденная операция не подтвердила точный текущий финансовый результат.",
      );
    return prior;
  }
  const savedSources = await readBrokerSources(monthId);
  const savedSource = savedSources.items.find(
    (item) => item.intake_id === intakeId && item.document_sha256 === sourceDocumentSha256,
  );
  const savedOperation = savedSource?.operation_issues?.find(
    (candidate) =>
      candidate.occurrence.import_id === operation.occurrence.import_id &&
      candidate.occurrence.ordinal === operation.occurrence.ordinal,
  );
  if (
    savedSources.reporting_month_id !== monthId ||
    savedOperation?.action !== "review" ||
    savedOperation.classification !== "external_deposit" ||
    savedOperation.account_id !== operation.account_id ||
    savedOperation.date !== operation.date ||
    savedOperation.signed_amount !== operation.signed_amount ||
    savedOperation.currency !== operation.currency ||
    savedOperation.narrative !== operation.narrative
  )
    throw new Error(
      "Решение по этому пополнению изменилось или строка уже снята с рассмотрения. Перечитай выписку; запись не выполнена.",
    );
  const confirmedIntent: MoneyIntent = {
    ...intent,
    money_decisions: [
      {
        ...decision,
        owner_flow_intent: {
          ...proposed.owner_flow_intent,
          claims: ownerCashClaimsFor(proposed.h2_plan),
        },
      },
    ],
  };
  const preview = await previewBrokerMoney([file], confirmedIntent);
  if (
    preview.reporting_month_id !== monthId ||
    preview.account_id !== operation.account_id ||
    preview.base_request_id !== baseRequestId ||
    !preview.can_apply ||
    preview.decisions.length !== 1 ||
    preview.decisions[0].decision.role !== "account_funding" ||
    !exactOccurrenceSet(preview.decisions[0].occurrences.map(moneyOccurrenceKey), [occurrenceKey])
  )
    throw new Error("Пополнение изменилось или требует проверки; запись не выполнена.");
  return applyPreparedMoney(
    file,
    confirmedIntent,
    preview,
    {
      intake_id: intakeId,
      import_id: operation.occurrence.import_id,
      ordinal: operation.occurrence.ordinal,
    },
    attemptRequestId,
  );
}
async function persistInvestmentProof(
  monthId: number,
  xmlFiles: File[],
  pdf: File,
  monthEnd: string,
) {
  const preview = await previewSourceReports(xmlFiles, pdf, false);
  if (
    preview.pdf_period.covered_to !== monthEnd ||
    !preview.intervals.length ||
    preview.intervals.some((interval) => interval.closing_date !== monthEnd)
  )
    throw new Error("Период PDF не совпадает с XML выбранного месяца.");
  const persistence = preview.persistence;
  if (
    !persistence?.available &&
    persistence?.reason_codes.includes("investment_proof_already_saved") &&
    persistence.proof_ids?.length
  ) {
    // The backend preview reached the exact same PDF and XML originals and
    // recognized their already-current proof. Confirm those exact proof ids
    // with an independent GET so reselect after Reload remains idempotent.
    const saved = await getInvestmentReports();
    const proofs = saved.reports.filter((report) =>
      persistence.proof_ids?.includes(report.proof_id),
    );
    if (
      proofs.length === persistence.proof_ids.length &&
      proofs.every(
        (report) =>
          report.status === "current" &&
          report.financial_authority === "none" &&
          report.interval !== null &&
          report.covered_to === monthEnd &&
          report.interval.closing_date === monthEnd,
      )
    ) {
      if (proofs.some((report) => !report.filename)) {
        const pdfSha = (await brokerFileIdentity(pdf)).document_sha256;
        const savedName = await saveInvestmentProofDisplayName(monthId, pdfSha, pdf.name);
        if (savedName.financial_effects !== 0 || savedName.saved_proofs < 1)
          throw new Error("Имя файла не сохранено в списке текущих сверок.");
        const named = await getInvestmentReports();
        const currentNamed = named.reports.filter(
          (report) =>
            report.pdf_sha256 === pdfSha &&
            report.status === "current" &&
            report.filename === pdf.name &&
            report.covered_to === monthEnd &&
            report.interval?.closing_date === monthEnd,
        );
        if (currentNamed.length !== persistence.proof_ids.length)
          throw new UnconfirmedWriteError(
            "имени PDF",
            "Сохранение имени файла не подтвердилось точным чтением.",
          );
      }
      return preview;
    }
    throw new UnconfirmedWriteError(
      "сверки инвестиционного PDF",
      "Точное текущее подтверждение PDF не совпало с независимым чтением.",
    );
  }
  if (!persistence?.available || !persistence.form_token || !persistence.preview_digest)
    throw new Error("PDF не удалось однозначно сверить с XML.");
  const exactScopes = new Set(
    preview.intervals.map((interval) => `${interval.source_account}:${interval.closing_date}`),
  );
  if (
    persistence.replacements.some(
      (replacement) =>
        replacement.covered_to !== monthEnd ||
        !exactScopes.has(`${replacement.source_account}:${replacement.covered_to}`),
    )
  )
    throw new Error("Новая сверка не покрывает ровно прежние счета и период.");
  const requestId = crypto.randomUUID().replaceAll("-", "");
  try {
    let ack: InvestmentProofAck;
    try {
      ack = await confirmInvestmentReport({
        request_id: requestId,
        preview_digest: persistence.preview_digest,
        form_token: persistence.form_token,
        replace_existing: persistence.replacements.length > 0,
        display_filename: pdf.name,
      });
    } catch {
      // The request id is stable for this single attempt. A lost ACK is recovered
      // from the proof-request reader; never issue a second confirmation.
      ack = await getInvestmentProofRequest(requestId);
    }
    if (
      ack.request_id !== requestId ||
      ack.preview_digest !== persistence.preview_digest ||
      ack.financial_authority !== "none" ||
      !ack.current ||
      !ack.proof_ids.length
    )
      throw new Error("PDF-сверка сохранена без подтверждённого актуального результата.");
    const readback = await getInvestmentProofRequest(requestId);
    const saved = await getInvestmentReports();
    if (
      readback.request_id !== requestId ||
      readback.preview_digest !== persistence.preview_digest ||
      !readback.current ||
      readback.financial_authority !== "none" ||
      JSON.stringify(readback.proof_ids) !== JSON.stringify(ack.proof_ids) ||
      !ack.proof_ids.every((id) =>
        saved.reports.some(
          (row) => row.proof_id === id && row.status === "current" && row.interval !== null,
        ),
      )
    )
      throw new Error("Независимое чтение не подтвердило PDF-сверку.");
    return preview;
  } catch (error) {
    throw new UnconfirmedWriteError(
      "сверки инвестиционного PDF",
      error instanceof Error ? error.message : "точное чтение результата не завершилось.",
    );
  }
}

/** Runs the existing source, BrokerMonth, Money, and PDF-proof contracts after one explicit file selection. */
export async function processBrokerMonthlyFiles(
  month: Pick<ReportingMonth, "id" | "status" | "year" | "month">,
  files: File[],
  sources: { items: BrokerSource[] },
  uploadResults: {
    index: number;
    item: BrokerSource | null;
    error: { code: string; message: string } | null;
  }[],
  uploadIdentities: { index: number; documentSha256: string; filenameDigest: string }[] = [],
): Promise<BrokerWorkflowResult> {
  const outcomesByIndex = new Map(uploadResults.map((outcome) => [outcome.index, outcome]));
  const identityByIndex = new Map(uploadIdentities.map((identity) => [identity.index, identity]));
  const rows: BrokerWorkflowFileResult[] = files.map((file, index) => {
    const outcome = outcomesByIndex.get(index);
    const identity = identityByIndex.get(index);
    const documentSha256 = outcome?.item?.document_sha256 ?? identity?.documentSha256;
    const filenameDigest = outcome?.item?.filename_digest ?? identity?.filenameDigest;
    return {
      name: file.name,
      sourceKind: outcome?.item?.kind,
      uploadIndex: index,
      ...(documentSha256 ? { documentSha256 } : {}),
      ...(filenameDigest ? { filenameDigest } : {}),
      ...(outcome?.item?.intake_id == null ? {} : { intakeId: outcome.item.intake_id }),
      identityKey: brokerWorkflowIdentityKey({
        uploadIndex: index,
        documentSha256,
        filenameDigest,
      }),
      status: outcome?.error
        ? outcome.error.code === "broker_source_investment_pdf"
          ? "saved"
          : "failed"
        : outcome?.item
          ? "saved"
          : "failed",
      summary:
        outcome?.error?.code === "broker_source_investment_pdf"
          ? "Инвестиционный PDF принят для сверки."
          : (outcome?.error?.message ??
            (outcome?.item ? "Оригинал сохранён." : "Результат загрузки не подтверждён.")),
    };
  });
  const entries = rows.map((row) => ({
    row,
    file: files[row.uploadIndex ?? 0],
    outcome: outcomesByIndex.get(row.uploadIndex ?? 0),
  }));
  const xmlRows = entries.filter((entry) => entry.outcome?.item?.kind === "mybroker_xml");
  const investmentPdfs = entries.filter(
    (entry) => entry.outcome?.error?.code === "broker_source_investment_pdf",
  );
  const incomePdfs = entries.filter((entry) => entry.outcome?.item?.kind === "income_pdf");
  const xmlFiles = xmlRows.map((entry) => entry.file);
  const acceptedAliases = new Map<string, number>();
  const acceptedXmlAccounts = new Set<number>();
  const monthEnd = new Date(Date.UTC(month.year, month.month, 0)).toISOString().slice(0, 10);

  if (month.status !== "draft") {
    for (const row of rows) {
      row.status = "failed";
      row.summary = "Месяц закрыт; сохранённые данные не изменены.";
    }
    return projectBrokerWorkflowResult(rows, { closedMonth: true });
  }

  let mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>> = [];
  let accounts: Awaited<ReturnType<typeof listAccounts>> = [];
  try {
    [mappings, accounts] = await Promise.all([
      listBrokerIdentityMappings("alfa_mybroker"),
      listAccounts(),
    ]);
  } catch {
    for (const { row } of xmlRows) {
      row.status = "partial";
      row.summary = "Оригинал сохранён; сопоставление счёта не удалось проверить.";
    }
  }

  for (const { row, file, outcome } of xmlRows) {
    if (!outcome?.item) continue;
    let verifiedBase: BrokerMonthReadback | null = null;
    let verifiedAccount: Awaited<ReturnType<typeof listAccounts>>[number] | null = null;
    let verifiedPayoutCount: number | null = null;
    try {
      const source = outcome.item;
      row.intakeId = source.intake_id ?? undefined;
      if (
        !sources.items.some(
          (saved) =>
            saved.kind === "mybroker_xml" &&
            saved.document_sha256 === source.document_sha256 &&
            saved.filename_digest === source.filename_digest,
        )
      )
        throw new Error("Не удалось подтвердить сохранение исходного XML повторным чтением.");
      const account = accountFor(source, mappings, accounts);
      let base = account
        ? (await listBrokerMonths(month.id)).find(
            (batch) =>
              batch.accepted.document?.document_sha256 === source.document_sha256 &&
              batch.account_id === account?.id,
          )
        : undefined;
      let preview: Awaited<ReturnType<typeof previewBrokerMonth>> | null = null;
      if (!base && !account) {
        row.status = "partial";
        row.summary = "Оригинал сохранён; точный идентификатор не определяет счёт однозначно.";
        continue;
      }
      if (!account) throw new Error("Счёт выписки не определён.");
      if (!base) {
        const priorSlotSources = sources.items.filter(
          (saved) =>
            saved.kind === "mybroker_xml" &&
            saved.slot === source.slot &&
            saved.document_sha256 !== source.document_sha256,
        );
        if (
          priorSlotSources.length > 1 ||
          priorSlotSources.some((saved) => saved.intake_id == null)
        ) {
          row.status = "partial";
          row.summary =
            "Оригинал сохранён; предыдущую выписку для этого счёта нельзя определить однозначно.";
          continue;
        }
        const intent = {
          reporting_month_id: month.id,
          account_id: account.id,
          ...(priorSlotSources[0]?.intake_id != null
            ? { replace_source_intake_id: priorSlotSources[0].intake_id }
            : {}),
        };
        if (intent.replace_source_intake_id != null) {
          row.status = "partial";
          row.summary = `Оригинал сохранён; перед заменой выписки №${intent.replace_source_intake_id} нужно проверить и подтвердить замену в разборе месяца.`;
          continue;
        }
        preview ??= await previewBrokerMonth(file, intent);
        const expectedIdentities = [
          ...new Set([source.filename_account, ...source.source_accounts].filter(Boolean)),
        ] as string[];
        if (!usableMonthPreview(preview, account.id, mappings, expectedIdentities)) {
          row.status = "partial";
          row.summary = "Оригинал сохранён; счёт или бумаги требуют проверки.";
          row.details = [
            ...preview.conflicts,
            ...preview.exceptions,
            ...(preview.identity?.evidence_gaps.map((gap) => gap.code) ?? []),
          ];
          continue;
        }
        const requestId = crypto.randomUUID();
        let accepted: BrokerMonthReadback | null = null;
        try {
          accepted = await applyBrokerMonth(
            file,
            intent,
            preview.confirmation_digest,
            requestId,
            preview.account_bindings,
            preview.cash_reconciliation?.balance_id,
          );
        } catch {
          // A lost Apply acknowledgement is ambiguous. Read the exact request
          // once before reporting partial; never send a second financial write.
          try {
            base = await readBrokerMonth(requestId);
            validateMonthReadback(base, month.id, account.id, source.document_sha256, requestId);
            if (base.confirmation_digest !== preview.confirmation_digest)
              throw new Error("Сохранённая запись относится к другому расчёту выписки.");
          } catch {
            throw new UnconfirmedWriteError(
              "Позиции и сделки выписки",
              "Запись выписки не подтверждена точным чтением; повторная отправка не выполнялась.",
            );
          }
        }
        if (accepted) {
          if (
            accepted.request_id !== requestId ||
            accepted.confirmation_digest !== preview.confirmation_digest ||
            accepted.reporting_month_id !== month.id ||
            accepted.account_id !== account.id ||
            accepted.status !== "draft" ||
            accepted.accepted.document?.document_sha256 !== source.document_sha256
          )
            throw new Error("Ответ сервера относится к другому финансовому результату.");
          try {
            base = await readBrokerMonth(requestId);
            validateMonthReadback(base, month.id, account.id, source.document_sha256, requestId);
            if (
              accepted.accepted.source_digest !== base.accepted.source_digest ||
              accepted.accepted.projection_digest !== base.accepted.projection_digest
            )
              throw new Error("Повторное чтение отличается от подтверждённого результата записи.");
          } catch {
            throw new UnconfirmedWriteError(
              "Позиции и сделки выписки",
              "Ответ на сохранение получен, но независимое чтение не подтвердило результат.",
            );
          }
        }
      } else {
        validateMonthReadback(base, month.id, account.id, source.document_sha256);
        try {
          const exactBase = await readBrokerMonth(base.request_id);
          validateMonthReadback(
            exactBase,
            month.id,
            account.id,
            source.document_sha256,
            base.request_id,
          );
          base = exactBase;
        } catch {
          throw new UnconfirmedWriteError(
            "Позиции и сделки выписки",
            "Сохранённая выписка не подтвердилась точным повторным чтением.",
          );
        }
      }
      if (!base) throw new Error("Повторное чтение не подтвердило финансовую запись.");
      verifiedBase = base;
      verifiedAccount = account;
      row.confirmed = ["Позиции, остаток и сделки XML записаны и перечитаны"];
      row.summary = "Финансовая часть XML подтверждена чтением.";
      acceptedXmlAccounts.add(account.id);
      for (const identity of new Set([source.filename_account, ...source.source_accounts]))
        if (identity) acceptedAliases.set(identity, account.id);
      const document = base.accepted.document;
      if (!document) throw new Error("В сохранённой записи отсутствуют разобранные операции.");
      const tradeIdentities = new Set(document.trades.map((trade) => trade.identity));
      const hasStandaloneMoney =
        (document.money?.length ?? 0) > 0 &&
        document.money.some(
          (operation) =>
            operation.kind !== "settlement" ||
            !operation.trade_identity ||
            !tradeIdentities.has(operation.trade_identity),
        );
      // Settlement rows already represented by the exact accepted trade cash leg
      // are processed by BrokerMonth Apply. Money's independent evidence contract
      // intentionally has no action for those rows.
      const money = await applyRecognizedMoney(file, base);
      row.attemptNeedsReview = money.statementNeedsReview;
      row.financialReadbackVerified = true;
      let payoutCount: number;
      try {
        const flows = await listInvestmentFlows(month.id, account.id);
        verifiedPayoutCount = flows.filter(
          (flow) => flow.flow_type === "coupon" || flow.flow_type === "dividend",
        ).length;
        payoutCount = verifiedPayoutCount;
      } catch {
        throw new UnconfirmedWriteError(
          PAYOUT_READ_UNCONFIRMED_PHASE,
          "Точное чтение сохранённых выплат недоступно; повторной записи не было.",
        );
      }
      const sourceItem = sources.items.find(
        (item) =>
          item.document_sha256 === source.document_sha256 &&
          item.filename_digest === source.filename_digest,
      );
      const sourceIssues = sourceItem?.operation_issues ?? [];
      const acceptedMoney = money.moneyRead?.accepted as
        | { occurrences?: { import_id: number; ordinal: number }[] }
        | undefined;
      const acceptedOrdinals = new Set(
        (acceptedMoney?.occurrences ?? [])
          .filter((occurrence) => occurrence.import_id === base?.import_id)
          .map((occurrence) => occurrence.ordinal),
      );
      row.operationIssues = sourceIssues
        .filter((operation) => !acceptedOrdinals.has(operation.occurrence.ordinal))
        .map((operation) => ({
          ...operation,
          declined: sourceItem?.money_decisions?.some(
            (choice) =>
              choice.ordinal === operation.occurrence.ordinal &&
              choice.classification === "unknown" &&
              choice.status === "confirmed",
          ),
        }));
      if (hasStandaloneMoney && money.moneyRead)
        row.confirmed.push("Подготовленные денежные операции записаны и перечитаны");
      row.status =
        row.operationIssues.length === 0 && !money.statementNeedsReview ? "processed" : "partial";
      let endingCash = base.accepted.cash_reconciliation?.statement_amount ?? null;
      if (endingCash === null) {
        try {
          const balances = await listCashBalances(month.id);
          const balance = balances.find((item) => item.id === base?.accepted.cash_id);
          if (balance && balance.reporting_month_id === month.id)
            endingCash =
              typeof balance.amount === "string" ? balance.amount : balance.amount.amount;
        } catch {
          // An exact saved cash row is stronger evidence than an absent preview
          // reconciliation. Leave the amount unconfirmed when it cannot be read.
        }
      }
      const { payoutIssues, fundingTransferIssues } = splitBrokerOperationIssues(
        row.operationIssues,
      );
      const payoutState = payoutIssues.length ? "Нужна проверка" : payoutCountLabel(payoutCount);
      row.accountId = account.id;
      row.accountName = account.name;
      row.positions = base.accepted.position_ids.length;
      row.trades = base.accepted.trade_ids.length;
      row.endingCash = endingCash;
      row.confirmedPayoutCount = payoutCount;
      row.payouts = payoutState;
      row.payoutsStatus = payoutIssues.length ? "needs_review" : "ready";
      row.financialReadbackVerified = true;
      row.fundingTransferStatus = fundingTransferIssues.length ? "needs_review" : "none";
      const verifiedSummary = [
        `позиции: ${base.accepted.position_ids.length}`,
        `остаток: ${endingCash == null ? "не подтверждён" : formatMoney(endingCash)}`,
        `сделки: ${base.accepted.trade_ids.length}`,
        `выплаты: ${payoutState}`,
      ].join(" · ");
      row.summary =
        row.status === "processed"
          ? hasStandaloneMoney
            ? `Счёт «${account.name}»: ${verifiedSummary}.`
            : `Счёт «${account.name}»: ${verifiedSummary}; расчёты сделок включены в подтверждённые сделки.`
          : `Счёт «${account.name}»: ${verifiedSummary}; отдельные операции не подтверждены.`;
      if (row.status === "partial") {
        row.details = [
          ...new Set([...base.exceptions, ...(money.statementRead?.exceptions ?? [])]),
        ];
        row.issues = sourceItem?.review_issues ?? [];
        row.intakeId = source.intake_id ?? undefined;
      }
    } catch (error) {
      if (error instanceof UnconfirmedWriteError) {
        row.status = "unconfirmed";
        row.unconfirmed = error.phase;
        if (row.financialReadbackVerified !== true) row.financialReadbackVerified = false;
        row.summary = `${row.confirmed?.length ? `${row.confirmed.join("; ")}. ` : "Оригинал сохранён. "}${error.phase}: результат записи не подтверждён точным чтением. ${error.message}`;
        if (verifiedBase && verifiedAccount) {
          const sourceItem = sources.items.find(
            (item) =>
              item.document_sha256 === outcome.item?.document_sha256 &&
              item.filename_digest === outcome.item?.filename_digest,
          );
          const operationIssues = (sourceItem?.operation_issues ?? []).map((operation) => ({
            ...operation,
            declined: sourceItem?.money_decisions?.some(
              (choice) =>
                choice.ordinal === operation.occurrence.ordinal &&
                choice.classification === "unknown" &&
                choice.status === "confirmed",
            ),
          }));
          const { fundingTransferIssues } = splitBrokerOperationIssues(operationIssues);
          row.accountId = verifiedAccount.id;
          row.accountName = verifiedAccount.name;
          row.positions = verifiedBase.accepted.position_ids.length;
          row.trades = verifiedBase.accepted.trade_ids.length;
          row.endingCash = verifiedBase.accepted.cash_reconciliation?.statement_amount ?? null;
          row.operationIssues = operationIssues;
          row.payouts = "не подтверждены чтением";
          row.payoutsStatus = "unavailable";
          row.fundingTransferStatus = fundingTransferIssues.length ? "needs_review" : "none";
          row.summary = `${row.confirmed?.length ? `${row.confirmed.join("; ")}. ` : ""}Счёт «${verifiedAccount.name}»: позиции ${row.positions}; остаток ${row.endingCash == null ? "не подтверждён" : formatMoney(row.endingCash)}; сделки ${row.trades}; выплаты ${row.payouts}. ${error.phase}: результат записи не подтверждён точным чтением.`;
        }
      } else {
        row.status = "partial";
        row.attemptNeedsReview = true;
        row.summary = `${row.confirmed?.length ? `${row.confirmed.join("; ")}. ` : "Оригинал сохранён; "}${error instanceof Error ? error.message : "результат обработки требует разбора"}`;
        row.intakeId = outcome?.item?.intake_id ?? undefined;
        const readback = verifiedBase;
        const accountReadback = verifiedAccount;
        if (!readback || !accountReadback) continue;
        let endingCash: string | null =
          readback.accepted.cash_reconciliation?.statement_amount ?? null;
        let payoutCount: number | null = verifiedPayoutCount;
        try {
          const [balances, flows] = await Promise.all([
            listCashBalances(month.id),
            verifiedPayoutCount === null ? listInvestmentFlows(month.id, accountReadback.id) : null,
          ]);
          const balance = balances.find((item) => item.id === readback.accepted.cash_id);
          if (balance)
            endingCash =
              typeof balance.amount === "string" ? balance.amount : balance.amount.amount;
          if (flows) {
            payoutCount = flows.filter(
              (flow) => flow.flow_type === "coupon" || flow.flow_type === "dividend",
            ).length;
            verifiedPayoutCount = payoutCount;
          }
        } catch {
          // Keep exact XML facts and report unavailable payout reads honestly.
        }
        const sourceItem = sources.items.find(
          (item) =>
            item.document_sha256 === outcome?.item?.document_sha256 &&
            item.filename_digest === outcome?.item?.filename_digest,
        );
        row.operationIssues = sourceItem?.operation_issues ?? [];
        const { payoutIssues, fundingTransferIssues } = splitBrokerOperationIssues(
          row.operationIssues,
        );
        row.accountId = accountReadback.id;
        row.accountName = accountReadback.name;
        row.positions = readback.accepted.position_ids.length;
        row.trades = readback.accepted.trade_ids.length;
        row.endingCash = endingCash;
        if (payoutCount != null) row.confirmedPayoutCount = payoutCount;
        row.payouts = payoutIssues.length
          ? "Нужна проверка"
          : payoutCount === null
            ? "не подтверждены чтением"
            : payoutCountLabel(payoutCount);
        row.payoutsStatus = payoutIssues.length
          ? "needs_review"
          : payoutCount === null
            ? "unavailable"
            : "ready";
        row.fundingTransferStatus = fundingTransferIssues.length ? "needs_review" : "none";
        row.summary = `Счёт «${accountReadback.name}»: позиции ${readback.accepted.position_ids.length}; остаток ${endingCash == null ? "не подтверждён" : formatMoney(endingCash)}; сделки ${readback.accepted.trade_ids.length}; выплаты ${row.payouts}.`;
      }
    }
  }

  if (investmentPdfs.length) {
    if (!xmlFiles.length) {
      for (const { row } of investmentPdfs) {
        row.status = "partial";
        row.summary = "PDF сохранён для сеанса; без XML сверить выплаты нельзя.";
      }
    } else {
      for (const { row, file } of investmentPdfs) {
        try {
          const preview = await persistInvestmentProof(month.id, xmlFiles, file, monthEnd);
          row.status = "processed";
          row.confirmed = ["Сверка PDF сохранена и перечитана"];
          const xmlPayouts = preview.intervals.reduce(
            (count, interval) => count + interval.reconciliation.xml_payout_occurrences,
            0,
          );
          const linkedPayouts = preview.intervals.reduce(
            (count, interval) => count + interval.reconciliation.linked_payout_occurrences,
            0,
          );
          const linkedPdfRows = preview.pdf_linked_payout_rows;
          const totalPdfRows = preview.pdf_payout_rows;
          row.summary = `PDF: ${linkedPdfRows}/${totalPdfRows} строк совпали; XML: ${linkedPayouts}/${xmlPayouts} выплат связаны. Сверка сохранена.`;
          if (
            linkedPdfRows !== totalPdfRows ||
            preview.intervals.some(
              (interval) =>
                interval.reconciliation.xml_payout_occurrences !==
                  interval.reconciliation.linked_payout_occurrences ||
                interval.unresolved_movements?.length ||
                interval.unallocated_payouts.length,
            )
          ) {
            row.status = "partial";
            row.details = preview.intervals.flatMap((interval) => [
              ...(interval.unresolved_movements ?? []).map((movement) => movement.reason),
              ...interval.unallocated_payouts.map((payout) => payout.reason),
            ]);
            row.summary = `Сверка PDF сохранена и перечитана; PDF ${linkedPdfRows}/${totalPdfRows} строк, XML ${linkedPayouts}/${xmlPayouts} выплат связаны. Часть данных требует сверки.`;
          }
        } catch (error) {
          if (error instanceof UnconfirmedWriteError) {
            row.status = "unconfirmed";
            row.unconfirmed = error.phase;
            row.summary = `Сверка инвестиционного PDF не подтверждена точным чтением: ${error.message}`;
          } else {
            row.status = "partial";
            row.summary = `PDF не сверён: ${error instanceof Error ? error.message : "результат требует разбора"}`;
          }
        }
      }
    }
  }

  if (incomePdfs.length) {
    const payoutRefreshAccounts = new Set<number>();
    let currentMappings = mappings;
    try {
      currentMappings = await listBrokerIdentityMappings("alfa_mybroker");
    } catch {
      // Keep the conservative first read; an unbound PDF account will remain partial.
    }
    for (const { row, file, outcome } of incomePdfs) {
      try {
        if (!outcome?.item) throw new Error("исходный PDF не подтверждён чтением");
        const applied = await resolveIncomePdf(
          file,
          outcome.item,
          month,
          currentMappings,
          accounts,
          acceptedAliases,
          acceptedXmlAccounts,
          payoutRefreshAccounts,
        );
        row.confirmed = applied.applied
          ? [`${applied.applied} депозитарных выплат записаны и перечитаны`]
          : [];
        const refreshed = await readBrokerSources(month.id);
        const saved = refreshed.items.find(
          (item) =>
            item.kind === "income_pdf" &&
            item.document_sha256 === outcome.item?.document_sha256 &&
            item.filename_digest === outcome.item?.filename_digest,
        );
        const accepted =
          applied.dependencyVerified &&
          saved?.state === "financial_data_accepted" &&
          saved.row_count != null &&
          saved.accepted_count === saved.row_count;
        if (accepted)
          row.confirmed = [
            `${saved?.accepted_count ?? applied.applied} депозитарных выплат записаны и перечитаны`,
          ];
        row.status = accepted ? "processed" : "partial";
        row.summary = accepted
          ? `Депозитарный PDF применён штатным импортом; ${saved.accepted_count ?? applied.applied} выплат проверены повторным чтением.`
          : applied.dependencyVerified
            ? `Записано и перечитано ${applied.applied} однозначных выплат; остальным строкам требуется разбор.`
            : "Депозитарный PDF сохранён; для его счётов нет принятого XML за выбранный месяц, сверка осталась частичной.";
      } catch (error) {
        if (error instanceof UnconfirmedWriteError) {
          row.status = "unconfirmed";
          row.unconfirmed = error.phase;
          row.summary = `Депозитарный PDF сохранён; результат записи не подтверждён точным чтением. ${error.message}`;
        } else {
          row.status = "partial";
          row.summary = `${row.confirmed?.length ? `${row.confirmed.join("; ")}. ` : "Депозитарный PDF сохранён; "}${error instanceof Error ? error.message : "сверка выплат осталась частичной"}`;
        }
      }
    }
    for (const accountId of payoutRefreshAccounts) {
      const accountRows = xmlRows.filter(({ row }) => row.accountId === accountId);
      for (const { row, outcome } of accountRows) {
        if (!outcome?.item) continue;
        try {
          const flows = await listInvestmentFlows(month.id, accountId);
          const payoutCount = flows.filter(
            (flow) => flow.flow_type === "coupon" || flow.flow_type === "dividend",
          ).length;
          const resolvesPayoutRead =
            row.unconfirmed === PAYOUT_READ_UNCONFIRMED_PHASE &&
            row.financialReadbackVerified === true;
          Object.assign(
            row,
            projectBrokerXmlSourceRow(
              {
                ...row,
                confirmedPayoutCount: payoutCount,
                payoutsStatus: "ready",
                ...(resolvesPayoutRead
                  ? {
                      unconfirmed: undefined,
                      status:
                        row.attemptNeedsReview || row.operationIssues?.length
                          ? "partial"
                          : "processed",
                    }
                  : {}),
              },
              outcome.item,
            ),
          );
        } catch {
          Object.assign(
            row,
            projectBrokerXmlSourceRow(
              {
                ...row,
                confirmedPayoutCount: undefined,
                payouts: "не подтверждены чтением",
                payoutsStatus: "unavailable",
              },
              outcome.item,
            ),
          );
        }
      }
    }
  }

  return projectBrokerWorkflowResult(rows);
}
