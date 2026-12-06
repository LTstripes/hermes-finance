import type { StatementApplyExpectation } from "../components/StatementImportPanel";
import { confirmStatementApply } from "../ui-v2/UiV2StatementImportSection";
import { listAccounts } from "./accounts";
import { listBrokerIdentityMappings } from "./brokerIdentityMappings";
import { applyStatementMoney, previewStatementMoney, readBrokerMoney } from "./brokerMoney";
import {
  applyBrokerMonth,
  type BrokerMonthReadback,
  listBrokerMonths,
  previewBrokerMonth,
  readBrokerMonth,
} from "./brokerMonths";
import { type BrokerSource, readBrokerSources } from "./brokerSources";
import { listInstruments } from "./instruments";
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

export type BrokerWorkflowFileResult = {
  name: string;
  status: "saved" | "processed" | "partial" | "failed" | "unconfirmed";
  summary: string;
  confirmed?: string[];
  unconfirmed?: string;
  details?: string[];
};

export type BrokerWorkflowResult = {
  status: "success" | "partial" | "failed" | "unconfirmed";
  title: string;
  summary: string;
  files: BrokerWorkflowFileResult[];
};

class UnconfirmedWriteError extends Error {
  constructor(
    readonly phase: string,
    message: string,
  ) {
    super(message);
  }
}

function accountFor(
  source: BrokerSource,
  mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>>,
  accounts: Awaited<ReturnType<typeof listAccounts>>,
) {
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
  return (
    preview.can_apply &&
    !preview.conflicts.length &&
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
        "Apply не подтверждён точным чтением; повторная запись не отправлялась.",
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
      "Apply не подтверждён точным чтением; повторная запись не отправлялась.",
    );
  }
  if (
    !applied.success ||
    applied.selected_count !== safeRows.length ||
    applied.items.length !== safeRows.length
  )
    throw new Error(applied.message ?? "Apply не подтвердил весь однозначный набор выплат");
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
      "Apply получил ответ, но независимое чтение выплат не подтвердило результат.",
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
    throw new Error("GET не подтвердил выписку, счёт или открытый месяц.");
}

async function applyRecognizedMoney(file: File, base: BrokerMonthReadback) {
  const plan = await previewStatementMoney(file, base.request_id);
  if (!plan.can_apply) {
    throw new Error("Денежные операции содержат спорные строки или требуют решения.");
  }
  if (
    plan.intent.reporting_month_id !== base.reporting_month_id ||
    plan.intent.account_id !== base.account_id ||
    plan.intent.base_request_id !== base.request_id
  )
    throw new Error("Money Preview относится к другой выписке.");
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
      "Money",
      "Apply ответил другим результатом денежных операций; точное подтверждение отсутствует.",
    );
  let read: Awaited<ReturnType<typeof readBrokerMoney>>;
  try {
    read = await readBrokerMoney(requestId);
  } catch {
    throw new UnconfirmedWriteError(
      "Money",
      applyError
        ? "Apply не подтверждён точным чтением; повторная запись не отправлялась."
        : "GET не подтвердил денежные операции; повторная запись не отправлялась.",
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
      "Money",
      "GET не подтвердил точное принятие денежных операций; повторная запись не отправлялась.",
    );
  return read;
}

async function persistInvestmentProof(xmlFiles: File[], pdf: File, monthEnd: string) {
  const preview = await previewSourceReports(xmlFiles, pdf, false);
  if (
    preview.pdf_period.covered_to !== monthEnd ||
    !preview.intervals.length ||
    preview.intervals.some((interval) => interval.closing_date !== monthEnd)
  )
    throw new Error("Период PDF не совпадает с XML выбранного месяца.");
  const persistence = preview.persistence;
  if (!persistence?.available || !persistence.form_token || !persistence.preview_digest)
    throw new Error("PDF не удалось однозначно сверить с XML.");
  if (persistence.replacements.length)
    throw new Error("Для этого периода уже есть другая сверка PDF.");
  const requestId = crypto.randomUUID().replaceAll("-", "");
  try {
    let ack: InvestmentProofAck;
    try {
      ack = await confirmInvestmentReport({
        request_id: requestId,
        preview_digest: persistence.preview_digest,
        form_token: persistence.form_token,
        replace_existing: false,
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
): Promise<BrokerWorkflowResult> {
  const rows: BrokerWorkflowFileResult[] = files.map((file, index) => {
    const outcome = uploadResults.find((row) => row.index === index);
    return {
      name: file.name,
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
  const xmlRows = rows
    .map((row, index) => ({
      row,
      file: files[index],
      outcome: uploadResults.find((result) => result.index === index),
    }))
    .filter((entry) => entry.file.name.toLowerCase().endsWith(".xml") && entry.outcome?.item);
  const investmentPdfs = rows
    .map((row, index) => ({
      row,
      file: files[index],
      outcome: uploadResults.find((result) => result.index === index),
    }))
    .filter((entry) => entry.outcome?.error?.code === "broker_source_investment_pdf");
  const incomePdfs = rows
    .map((row, index) => ({
      row,
      file: files[index],
      outcome: uploadResults.find((result) => result.index === index),
    }))
    .filter((entry) => entry.outcome?.item?.kind === "income_pdf");
  const resultFor = (file: File) => rows[files.indexOf(file)];
  const xmlFiles = xmlRows.map((entry) => entry.file);
  const acceptedAliases = new Map<string, number>();
  const acceptedXmlAccounts = new Set<number>();
  const monthEnd = new Date(Date.UTC(month.year, month.month, 0)).toISOString().slice(0, 10);

  if (month.status !== "draft") {
    return {
      status: "failed",
      title: "Импорт недоступен",
      summary: "Месяц закрыт; сохранённые данные не изменены.",
      files: rows,
    };
  }

  let mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>> = [];
  let accounts: Awaited<ReturnType<typeof listAccounts>> = [];
  try {
    [mappings, accounts] = await Promise.all([
      listBrokerIdentityMappings("alfa_mybroker"),
      listAccounts(),
    ]);
  } catch {
    for (const { file } of xmlRows) {
      const row = resultFor(file);
      if (row) {
        row.status = "partial";
        row.summary = "Оригинал сохранён; сопоставление счёта не удалось проверить.";
      }
    }
  }

  for (const { row, file, outcome } of xmlRows) {
    if (!outcome?.item) continue;
    try {
      const source = outcome.item;
      if (
        !sources.items.some(
          (saved) =>
            saved.kind === "mybroker_xml" &&
            saved.document_sha256 === source.document_sha256 &&
            saved.filename_digest === source.filename_digest,
        )
      )
        throw new Error("GET не подтвердил сохранение исходного XML.");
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
        const intent = { reporting_month_id: month.id, account_id: account.id };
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
              throw new Error("GET относится к другому результату Apply.");
          } catch {
            throw new UnconfirmedWriteError(
              "BrokerMonth",
              "Apply не подтверждён точным чтением; повторная запись не отправлялась.",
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
            throw new Error("Ответ Apply относится к другому финансовому результату.");
          try {
            base = await readBrokerMonth(requestId);
            validateMonthReadback(base, month.id, account.id, source.document_sha256, requestId);
            if (
              accepted.accepted.source_digest !== base.accepted.source_digest ||
              accepted.accepted.projection_digest !== base.accepted.projection_digest
            )
              throw new Error("GET отличается от подтверждённого результата Apply.");
          } catch {
            throw new UnconfirmedWriteError(
              "BrokerMonth",
              "Apply получил ответ, но независимое чтение не подтвердило результат.",
            );
          }
        }
      } else {
        validateMonthReadback(base, month.id, account.id, source.document_sha256);
      }
      if (!base) throw new Error("GET не подтвердил финансовую запись.");
      row.confirmed = ["Позиции, остаток и сделки XML записаны и перечитаны"];
      row.summary = "Финансовая часть XML подтверждена чтением.";
      acceptedXmlAccounts.add(account.id);
      for (const identity of new Set([source.filename_account, ...source.source_accounts]))
        if (identity) acceptedAliases.set(identity, account.id);
      const document = base.accepted.document;
      if (!document) throw new Error("GET не содержит разобранные операции.");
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
      const money = hasStandaloneMoney
        ? await applyRecognizedMoney(file, base)
        : { bookkeeping_ready: true, exceptions: [] as string[] };
      if (money.bookkeeping_ready && hasStandaloneMoney)
        row.confirmed.push("Денежные операции XML записаны и перечитаны");
      row.status = base.bookkeeping_ready && money.bookkeeping_ready ? "processed" : "partial";
      row.summary =
        row.status === "processed"
          ? hasStandaloneMoney
            ? `Счёт «${account.name}»: позиции, остаток, сделки и отдельные денежные операции записаны и перечитаны.`
            : `Счёт «${account.name}»: позиции, остаток и сделки записаны и перечитаны; расчёты сделок включены в подтверждённые сделки.`
          : `Счёт «${account.name}»: данные записаны и перечитаны; часть операций требует разбора.`;
      if (row.status === "partial")
        row.details = [...new Set([...base.exceptions, ...money.exceptions])];
    } catch (error) {
      if (error instanceof UnconfirmedWriteError) {
        row.status = "unconfirmed";
        row.unconfirmed = error.phase;
        row.summary = `${row.confirmed?.length ? `${row.confirmed.join("; ")}. ` : "Оригинал сохранён. "}${error.phase}: результат записи не подтверждён точным чтением. ${error.message}`;
      } else {
        row.status = "partial";
        row.summary = `${row.confirmed?.length ? `${row.confirmed.join("; ")}. ` : "Оригинал сохранён; "}${error instanceof Error ? error.message : "результат обработки требует разбора"}`;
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
          const preview = await persistInvestmentProof(xmlFiles, file, monthEnd);
          row.status = "processed";
          row.confirmed = ["Сверка PDF сохранена и перечитана"];
          row.summary = `Сверка сохранена и перечитана: ${preview.intervals.length} счёта, ${preview.pdf_payout_rows} выплат.`;
          if (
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
            row.summary =
              "Сверка PDF сохранена и перечитана; часть выплат или операций осталась без однозначной связи.";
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
        );
        row.confirmed = applied.applied
          ? [`${applied.applied} депозитарных выплат записаны и перечитаны`]
          : [];
        const refreshed = await readBrokerSources(month.id);
        const saved = refreshed.items.find(
          (item) =>
            item.kind === "income_pdf" && item.document_sha256 === outcome.item?.document_sha256,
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
  }

  const failedCount = rows.filter((row) => row.status === "failed").length;
  const partialCount = rows.filter((row) => row.status === "partial").length;
  const unconfirmedCount = rows.filter((row) => row.status === "unconfirmed").length;
  const processedCount = rows.filter((row) => row.status === "processed").length;
  const allCount = files.length;
  const allProcessed = allCount > 0 && processedCount === allCount;
  const nothingProcessed = processedCount === 0 && partialCount === 0 && unconfirmedCount === 0;
  return {
    status: allProcessed
      ? "success"
      : unconfirmedCount
        ? "unconfirmed"
        : nothingProcessed
          ? "failed"
          : "partial",
    title: allProcessed
      ? "Выписки успешно обработаны"
      : unconfirmedCount
        ? "Результат записи не подтверждён"
        : nothingProcessed
          ? "Не удалось обработать выписки"
          : "Выписки обработаны частично",
    summary: `${processedCount}/${allCount} файлов получили проверенный финансовый результат${failedCount ? `; ${failedCount} не сохранено` : ""}${partialCount ? `; ${partialCount} требуют разбора` : ""}${unconfirmedCount ? `; ${unconfirmedCount} результатов записи не подтверждено чтением` : ""}.`,
    files: rows,
  };
}
