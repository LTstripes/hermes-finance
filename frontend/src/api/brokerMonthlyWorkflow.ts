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
  type MoneyDecision,
  type MoneyIntent,
  type MoneyPreview,
  type MoneyReadback,
  type BrokerSourceMoneyGuard,
  prepareBrokerMoney,
  previewBrokerMoney,
  readBrokerMoney,
} from "./brokerMoney";
import { ownerCashClaimsFor } from "./brokerMoneyClaims";
import { type BrokerMonthReadback, listBrokerMonths, readBrokerMonth } from "./brokerMonths";
import {
  type BrokerSource,
  type BrokerSourceOperation,
  autoProcessBrokerXmlSource,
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

const AUTO_XML_UNCONFIRMED =
  "\u0410\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0430\u044f \u043e\u0431\u0440\u0430\u0431\u043e\u0442\u043a\u0430 XML";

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

/** Resolves a saved source for the manual review UI; automatic eligibility is backend-only. */
export function accountForReview(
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
  const targets = new Set(
    evidence.flatMap((item) => (item.state === "matched" ? [item.account.id] : [])),
  );
  if (targets.size !== 1) return null;
  return accounts.find((account) => account.id === [...targets][0]) ?? null;
}

function autoProcessPhaseLabel(phase: string | null) {
  if (phase === "money") return "Денежные операции";
  if (phase === "statement_evidence") return "Подтверждение сделок";
  if (phase === "base") return "XML";
  if (phase === "payouts" || phase === PAYOUT_READ_UNCONFIRMED_PHASE)
    return PAYOUT_READ_UNCONFIRMED_PHASE;
  return phase ?? undefined;
}

async function autoProcessFinancialPhasesVerified(
  exact: BrokerMonthReadback,
  source: BrokerSource,
  monthId: number,
) {
  const document = exact.accepted.document;
  if (!baseReadbackIsCurrent(exact) || !document || source.review_issues?.length) return false;
  const baseExceptions = exact.exceptions ?? [];
  const declined = new Set(
    (source.money_decisions ?? [])
      .filter((choice) => choice.classification === "unknown" && choice.status === "confirmed")
      .map((choice) => `${exact.import_id}:money:${choice.ordinal}`),
  );
  if (
    (source.operation_issues ?? []).some(
      (operation) => !declined.has(moneyOccurrenceKey(operation.occurrence)),
    )
  )
    return false;

  const tradeIdentities = new Set(document.trades.map((trade) => trade.identity));
  const standaloneRows = document.money.filter(
    (row) =>
      row.kind !== "settlement" || !row.trade_identity || !tradeIdentities.has(row.trade_identity),
  );
  if (!standaloneRows.length)
    return exact.bookkeeping_ready === true || baseExceptions.length === 0;

  const material = JSON.stringify([
    "broker-xml-auto-statement",
    exact.request_id,
    source.document_sha256,
    source.filename_digest,
  ]);
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(material));
  const statementRequestId = [...new Uint8Array(bytes)]
    .map((value) => value.toString(16).padStart(2, "0"))
    .join("");

  const covered = new Set<string>();
  const v2 = exact.money_acceptance;
  if (v2?.contract_version === "broker_money_v2" && moneyReceiptIsCurrent(v2, exact, monthId)) {
    const proof = v2.accepted as { occurrences?: unknown } | null;
    const occurrences = strictMoneyOccurrences(proof?.occurrences, exact.import_id, true);
    if (occurrences) for (const occurrence of occurrences) covered.add(occurrence);
  }

  let v3: MoneyReadback | null | undefined = null;
  if (v2?.contract_version === "broker_money_v3" && v2.request_id === statementRequestId) {
    v3 = v2;
  } else {
    try {
      v3 = (await readBrokerMonth(statementRequestId)) as unknown as MoneyReadback;
    } catch (error) {
      if (!(error instanceof ApiClientError && error.status === 404)) return false;
    }
  }
  if (v3?.contract_version === "broker_money_v3") {
    const proof = v3.accepted as {
      occurrences?: unknown;
      statement_evidence?: {
        typed_evidence?: {
          issues?: unknown[];
          ignored_money?: unknown[];
          internal_funding?: unknown[];
        };
        trade_only_bindings?: unknown[];
      };
      statement_groups?: unknown[];
    } | null;
    const evidence = proof?.statement_evidence;
    const typed = evidence?.typed_evidence;
    const hasEmptyTargetEvidence =
      nonEmptyArray(typed?.ignored_money) ||
      nonEmptyArray(typed?.internal_funding) ||
      nonEmptyArray(evidence?.trade_only_bindings);
    if (
      moneyReceiptIsCurrent(v3, exact, monthId, "broker_money_v3", true, statementRequestId) &&
      evidence &&
      typed &&
      Array.isArray(typed.issues) &&
      typed.issues.length === 0 &&
      ((v3.targets?.length ?? 0) > 0 || hasEmptyTargetEvidence)
    ) {
      const occurrences = v3MoneyOccurrences(proof, typed, exact.import_id);
      if (occurrences) for (const occurrence of occurrences) covered.add(occurrence);
    }
  }

  return standaloneRows.every((row) => {
    const key = `${exact.import_id}:money:${row.ordinal}`;
    return covered.has(key) || declined.has(key);
  });
}

function baseReadbackIsCurrent(exact: BrokerMonthReadback) {
  return (
    exact.status === "draft" &&
    exact.accepted.document !== null &&
    (exact.exceptions ?? []).every((code) => code === "money_semantics_unsupported")
  );
}

function nonEmptyArray(value: unknown): value is unknown[] {
  return Array.isArray(value) && value.length > 0;
}

function moneyReceiptIsCurrent(
  read: MoneyReadback,
  exact: BrokerMonthReadback,
  monthId: number,
  contract: MoneyReadback["contract_version"] = "broker_money_v2",
  allowEmptyTargets = false,
  requestId?: string,
) {
  return (
    read.contract_version === contract &&
    read.request_id.length > 0 &&
    (requestId === undefined || read.request_id === requestId) &&
    read.base_request_id === exact.request_id &&
    read.reporting_month_id === monthId &&
    read.account_id === exact.account_id &&
    /^[0-9a-f]{64}$/.test(read.confirmation_digest) &&
    (read.exceptions ?? []).every((code) => code === "money_semantics_unsupported") &&
    moneyTargetsAreCurrent(read.targets, read.current_targets, allowEmptyTargets)
  );
}

function moneyTargetsAreCurrent(
  targets: MoneyReadback["targets"] | undefined,
  currentTargets: MoneyReadback["current_targets"],
  allowEmptyTargets: boolean,
) {
  if (!Array.isArray(targets) || !Array.isArray(currentTargets)) return false;
  if (!allowEmptyTargets && (!targets.length || !currentTargets.length)) return false;
  const currentByKey = new Map<string, (typeof currentTargets)[number]>();
  for (const target of currentTargets) {
    if (!target.effective || target.exceptions.length > 0) return false;
    const key = JSON.stringify([target.role, target.target_id]);
    if (currentByKey.has(key)) return false;
    currentByKey.set(key, target);
  }
  const seen = new Set<string>();
  if (currentByKey.size !== targets.length) return false;
  return targets.every((target) => {
    if (!target.effective || target.exceptions.length > 0) return false;
    const key = JSON.stringify([target.role, target.target_id]);
    if (seen.has(key)) return false;
    seen.add(key);
    return currentByKey.has(key);
  });
}

function strictMoneyOccurrences(
  value: unknown,
  importId: number,
  required: boolean,
): string[] | null {
  if (!Array.isArray(value) || (required && value.length === 0)) return null;
  const seen = new Set<string>();
  const result: string[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) return null;
    const occurrence = entry as Record<string, unknown>;
    if (
      typeof occurrence.import_id !== "number" ||
      occurrence.import_id !== importId ||
      occurrence.section !== "money" ||
      typeof occurrence.ordinal !== "number" ||
      !Number.isInteger(occurrence.ordinal)
    )
      return null;
    const key = `${occurrence.import_id}:money:${occurrence.ordinal}`;
    if (seen.has(key)) return null;
    seen.add(key);
    result.push(key);
  }
  return result;
}

function optionalMoneyOccurrences(value: unknown, importId: number): string[] | null {
  if (value === undefined) return [];
  return strictMoneyOccurrences(value, importId, false);
}

function v3MoneyOccurrences(
  proof: Record<string, unknown> | null,
  typed: Record<string, unknown>,
  importId: number,
): string[] | null {
  if (!proof) return null;
  const result: string[] = [];
  const seen = new Set<string>();
  const add = (keys: string[] | null) => {
    if (!keys) return false;
    for (const key of keys) {
      if (seen.has(key)) return false;
      seen.add(key);
      result.push(key);
    }
    return true;
  };
  if (!add(optionalMoneyOccurrences(proof.occurrences, importId))) return null;

  const statementGroups = proof.statement_groups;
  if (statementGroups !== undefined) {
    if (!Array.isArray(statementGroups)) return null;
    for (const group of statementGroups) {
      if (!group || typeof group !== "object" || Array.isArray(group)) return null;
      const occurrences = (group as Record<string, unknown>).occurrences;
      if (!add(strictMoneyOccurrences(occurrences, importId, false))) return null;
    }
  }

  for (const field of ["ignored_money", "internal_funding"] as const) {
    const rows = typed[field];
    if (rows === undefined) continue;
    if (!Array.isArray(rows)) return null;
    for (const entry of rows) {
      if (!entry || typeof entry !== "object" || Array.isArray(entry)) return null;
      const row = entry as Record<string, unknown>;
      if (field === "internal_funding") {
        const occurrences = strictMoneyOccurrences([row.occurrence], importId, true);
        if (!add(occurrences)) return null;
        continue;
      }
      const occurrence = row;
      if (!occurrence || typeof occurrence !== "object" || Array.isArray(occurrence)) return null;
      const value = occurrence as Record<string, unknown>;
      const hasImportId = Object.hasOwn(value, "import_id");
      const hasSection = Object.hasOwn(value, "section");
      if (
        (hasImportId && (typeof value.import_id !== "number" || value.import_id !== importId)) ||
        (hasSection && value.section !== "money") ||
        typeof value.ordinal !== "number" ||
        !Number.isInteger(value.ordinal)
      )
        return null;
      const key = `${importId}:money:${value.ordinal}`;
      if (seen.has(key)) return null;
      seen.add(key);
      result.push(key);
    }
  }
  return result;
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
        try {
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
            throw new Error("Сохранение имени файла не подтвердилось точным чтением.");
          return { preview, proofIds: currentNamed.map((report) => report.proof_id), reused: true };
        } catch {
          throw new UnconfirmedWriteError(
            "имени PDF",
            "Сохранение имени файла не подтвердилось точным чтением.",
          );
        }
      }
      return { preview, proofIds: persistence.proof_ids, reused: true };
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
    return { preview, proofIds: readback.proof_ids, reused: false };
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
      sourceKind:
        outcome?.error?.code === "broker_source_investment_pdf"
          ? "investment_pdf"
          : outcome?.item?.kind,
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
    // XML account resolution is authoritative on the backend. Keep PDF handling
    // conservative when the optional mapping/account reads are unavailable.
  }

  for (const { row, file, outcome } of xmlRows) {
    if (!outcome?.item) continue;
    const source = outcome.item;
    const intakeId = source.intake_id;
    if (intakeId === null) continue;
    row.intakeId = intakeId;
    try {
      const result = await autoProcessBrokerXmlSource(month.id, intakeId, file);
      const processedSource = result.source ?? source;
      row.details = result.details;
      row.attemptNeedsReview =
        result.statement_needs_review ||
        (result.status === "partial" && Boolean(result.reason_code));
      row.unconfirmed = autoProcessPhaseLabel(result.unconfirmed_phase);
      row.accountId = result.account_id ?? undefined;
      row.accountName = result.account_name ?? undefined;
      row.positions = result.positions_count;
      row.trades = result.trades_count;
      row.endingCash = result.ending_cash;
      row.confirmedPayoutCount = result.payout_count ?? undefined;
      row.financialReadbackVerified =
        result.base != null &&
        (result.status !== "unconfirmed" ||
          result.unconfirmed_phase === "payouts" ||
          result.unconfirmed_phase === PAYOUT_READ_UNCONFIRMED_PHASE);
      row.operationIssues = (processedSource.operation_issues ?? [])
        .filter(
          (operation) => !result.accepted_money_ordinals?.includes(operation.occurrence.ordinal),
        )
        .map((operation) => ({
          ...operation,
          declined: processedSource.money_decisions?.some(
            (choice) =>
              choice.ordinal === operation.occurrence.ordinal &&
              choice.classification === "unknown" &&
              choice.status === "confirmed",
          ),
        }));
      if (result.base && result.account_id != null) {
        acceptedXmlAccounts.add(result.account_id);
        for (const alias of result.accepted_aliases ?? [])
          acceptedAliases.set(alias.identity, alias.account_id);
        row.confirmed = ["Позиции, остаток и сделки XML записаны и перечитаны"];
      }
      row.payoutsStatus = result.payout_count == null ? "unavailable" : "ready";
      row.payouts =
        result.payout_count == null
          ? "не подтверждены чтением"
          : payoutCountLabel(result.payout_count);
      const { payoutIssues, fundingTransferIssues } = splitBrokerOperationIssues(
        row.operationIssues,
      );
      if (payoutIssues.length) {
        row.payouts = "Нужна проверка";
        row.payoutsStatus = "needs_review";
      }
      row.fundingTransferStatus = fundingTransferIssues.length ? "needs_review" : "none";
      row.status = result.status;
      row.summary =
        result.status === "unconfirmed" && result.base
          ? `Позиции, остаток и сделки XML записаны и перечитаны; результат записи не подтверждён для последующих этапов. ${result.summary}`
          : result.summary;
      if (result.status === "unconfirmed")
        row.unconfirmed = autoProcessPhaseLabel(result.unconfirmed_phase) ?? "XML";
    } catch (error) {
      const ambiguous = !(
        error instanceof ApiClientError &&
        error.status >= 400 &&
        error.status < 500
      );
      if (!ambiguous) {
        row.status = "partial";
        row.summary =
          error instanceof Error ? error.message : "Автоматическая обработка XML требует проверки.";
        row.details = error instanceof ApiClientError ? [error.code] : [];
        continue;
      }
      // A composite POST may have committed one or more independent phases.
      // Never retry it: inspect the source and exact base receipt read-only.
      row.status = "unconfirmed";
      row.unconfirmed = "Автоматическая обработка XML";
      row.summary = "Ответ автоматической обработки не получен; повторная запись не отправлялась.";
      row.payouts =
        "\u043d\u0435 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u044b \u0447\u0442\u0435\u043d\u0438\u0435\u043c";
      row.payoutsStatus = "unavailable";
      try {
        const [sourcesRead, batchesRead] = await Promise.allSettled([
          readBrokerSources(month.id),
          listBrokerMonths(month.id),
        ]);
        const saved =
          sourcesRead.status === "fulfilled"
            ? sourcesRead.value.items.find(
                (item) =>
                  item.kind === "mybroker_xml" &&
                  item.intake_id === intakeId &&
                  item.document_sha256 === source.document_sha256 &&
                  item.filename_digest === source.filename_digest,
              )
            : undefined;
        if (saved) row.intakeId = saved.intake_id ?? row.intakeId;
        const recoverySource = saved ?? (sourcesRead.status === "rejected" ? source : undefined);
        const recoveryAccount = recoverySource
          ? accountForReview(recoverySource, mappings, accounts)
          : null;
        const recoveryAccountId =
          saved?.account_id ?? recoveryAccount?.id ?? source.account_id ?? undefined;
        const base =
          recoveryAccountId != null && batchesRead.status === "fulfilled"
            ? batchesRead.value.find(
                (batch) =>
                  batch.account_id === recoveryAccountId &&
                  batch.accepted.document?.document_sha256 === source.document_sha256,
              )
            : undefined;
        if (base) {
          const exact = await readBrokerMonth(base.request_id);
          validateMonthReadback(
            exact,
            month.id,
            base.account_id,
            source.document_sha256,
            base.request_id,
          );
          row.accountId = exact.account_id;
          row.accountName =
            accounts.find((account) => account.id === exact.account_id)?.name ??
            recoveryAccount?.name;
          row.positions = exact.accepted.position_ids.length;
          row.trades = exact.accepted.trade_ids.length;
          row.endingCash = exact.accepted.cash_reconciliation?.statement_amount ?? null;
          const recoveredSource = saved ?? recoverySource ?? source;
          const baseCurrent = baseReadbackIsCurrent(exact);
          if (baseCurrent) {
            acceptedXmlAccounts.add(exact.account_id);
            for (const identity of new Set([
              recoveredSource.filename_account,
              ...recoveredSource.source_accounts,
            ]))
              if (identity) acceptedAliases.set(identity, exact.account_id);
          }
          const financialPhasesVerified =
            baseCurrent &&
            (await autoProcessFinancialPhasesVerified(exact, recoveredSource, month.id));
          let allPhasesVerified = financialPhasesVerified;
          try {
            const flows = await listInvestmentFlows(month.id, exact.account_id);
            const payoutCount = flows.filter(
              (flow) => flow.flow_type === "coupon" || flow.flow_type === "dividend",
            ).length;
            row.confirmedPayoutCount = payoutCount;
            row.payouts = payoutCountLabel(payoutCount);
            row.payoutsStatus = "ready";
          } catch {
            allPhasesVerified = false;
            row.confirmedPayoutCount = undefined;
            row.payouts = "не подтверждены чтением";
            row.payoutsStatus = "unavailable";
            row.unconfirmed = financialPhasesVerified
              ? PAYOUT_READ_UNCONFIRMED_PHASE
              : AUTO_XML_UNCONFIRMED;
          }
          row.financialReadbackVerified = financialPhasesVerified;
          if (allPhasesVerified) {
            row.status = "processed";
            row.unconfirmed = undefined;
            row.attemptNeedsReview = false;
          } else {
            row.status = "unconfirmed";
            row.unconfirmed = financialPhasesVerified
              ? PAYOUT_READ_UNCONFIRMED_PHASE
              : AUTO_XML_UNCONFIRMED;
          }
          if (baseCurrent)
            row.confirmed = ["Базовая финансовая запись XML подтверждена независимым чтением"];
          row.summary = !baseCurrent
            ? `XML-выписка прочитана, но её актуальность не подтверждена. ${row.summary}`
            : row.financialReadbackVerified
              ? `Запись XML и применимые денежные этапы подтверждены независимым чтением. ${row.summary}`
              : `База XML подтверждена; результат последующих этапов обработки не подтверждён. ${row.summary}`;
        }
      } catch {
        row.details = ["auto_process_readback_unavailable"];
      }
    }
  }
  if (investmentPdfs.length) {
    if (!xmlFiles.length) {
      for (const { row } of investmentPdfs) {
        row.status = "partial";
        row.investmentProof = "awaiting_xml";
        row.summary = "PDF сохранён для сеанса; без XML сверить выплаты нельзя.";
      }
    } else {
      for (const { row, file } of investmentPdfs) {
        try {
          const { preview, proofIds, reused } = await persistInvestmentProof(
            month.id,
            xmlFiles,
            file,
            monthEnd,
          );
          row.status = reused ? "reused" : "processed";
          row.proofIds = proofIds;
          row.investmentProof = reused ? "reused" : "saved";
          const confirmation = reused
            ? "Использована ранее сохранённая сверка PDF"
            : "Сверка PDF сохранена и перечитана";
          row.confirmed = [confirmation];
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
          row.summary = `PDF: ${linkedPdfRows}/${totalPdfRows} строк совпали; XML: ${linkedPayouts}/${xmlPayouts} выплат связаны. ${confirmation}.`;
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
            row.summary = `${confirmation}; PDF ${linkedPdfRows}/${totalPdfRows} строк, XML ${linkedPayouts}/${xmlPayouts} выплат связаны. Часть данных требует сверки.`;
          }
        } catch (error) {
          if (error instanceof UnconfirmedWriteError) {
            row.status = "unconfirmed";
            row.unconfirmed = error.phase;
            row.summary = `Сверка инвестиционного PDF не подтверждена точным чтением: ${error.message}`;
          } else {
            row.status = "partial";
            row.investmentProof = "preview_failed";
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
