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
import {
  confirmInvestmentReport,
  getInvestmentProofRequest,
  getInvestmentReports,
  previewSourceReports,
} from "./sourceReportPreview";
import type { ReportingMonth } from "./types";

export type BrokerWorkflowFileResult = {
  name: string;
  status: "saved" | "processed" | "partial" | "failed";
  summary: string;
  details?: string[];
};

export type BrokerWorkflowResult = {
  status: "success" | "partial" | "failed";
  title: string;
  summary: string;
  files: BrokerWorkflowFileResult[];
};

function accountFor(
  source: BrokerSource,
  mappings: Awaited<ReturnType<typeof listBrokerIdentityMappings>>,
  accounts: Awaited<ReturnType<typeof listAccounts>>,
) {
  const identities = [
    ...new Set([source.filename_account, ...source.source_accounts].filter(Boolean)),
  ] as string[];
  if (!identities.length) return null;
  const targets = identities.map((identity) => {
    const matching = mappings.filter(
      (row) =>
        row.status === "effective" &&
        row.subject_kind === "account" &&
        row.provider_identity === identity,
    );
    return matching.length === 1 ? matching[0].hermes_target_id : null;
  });
  if (targets.some((id) => id === null) || new Set(targets).size !== 1) return null;
  return (
    accounts.find(
      (account) =>
        account.id === targets[0] &&
        account.status === "active" &&
        ["brokerage", "iis"].includes(account.account_type),
    ) ?? null
  );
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
  const accepted = plan.existing_request_id
    ? null
    : await applyStatementMoney(file, base.request_id, plan.confirmation_digest, requestId);
  if (
    accepted &&
    (accepted.request_id !== requestId ||
      accepted.confirmation_digest !== plan.confirmation_digest ||
      accepted.base_request_id !== base.request_id ||
      accepted.account_id !== base.account_id ||
      accepted.reporting_month_id !== base.reporting_month_id)
  )
    throw new Error("Apply ответил другим результатом денежных операций.");
  const read = await readBrokerMoney(requestId);
  if (
    read.request_id !== requestId ||
    (accepted !== null && read.confirmation_digest !== accepted.confirmation_digest) ||
    read.base_request_id !== base.request_id ||
    read.account_id !== base.account_id ||
    read.reporting_month_id !== base.reporting_month_id
  )
    throw new Error("GET не подтвердил денежные операции.");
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
  const ack = await confirmInvestmentReport({
    request_id: requestId,
    preview_digest: persistence.preview_digest,
    form_token: persistence.form_token,
    replace_existing: false,
  });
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
    .map((row, index) => ({ row, outcome: uploadResults.find((result) => result.index === index) }))
    .filter((entry) => entry.outcome?.item?.kind === "income_pdf");
  const resultFor = (file: File) => rows[files.indexOf(file)];
  const xmlFiles = xmlRows.map((entry) => entry.file);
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
      if (!account) {
        row.status = "partial";
        row.summary = "Оригинал сохранён; для счёта нет однозначной действующей привязки.";
        continue;
      }
      let base = (await listBrokerMonths(month.id)).find(
        (batch) =>
          batch.accepted.document?.document_sha256 === source.document_sha256 &&
          batch.account_id === account.id,
      );
      if (!base) {
        const intent = { reporting_month_id: month.id, account_id: account.id };
        const preview = await previewBrokerMonth(file, intent);
        const aliasesReusable =
          preview.account_aliases.length > 0 &&
          preview.account_aliases.every(
            (binding) =>
              binding.action === "reuse" &&
              binding.mapping_id !== null &&
              mappings.some(
                (mapping) =>
                  mapping.mapping_id === binding.mapping_id &&
                  mapping.provider_identity === binding.identity &&
                  mapping.hermes_target_id === binding.hermes_id &&
                  mapping.status === "effective",
              ),
          );
        const instrumentsReusable = (preview.identity?.instruments ?? []).every(
          (instrument) =>
            instrument.action === "reuse" &&
            instrument.mapping_action === "reuse" &&
            instrument.hermes_id !== null &&
            instrument.evidence_gaps.length === 0,
        );
        if (
          !preview.can_apply ||
          preview.conflicts.length ||
          !aliasesReusable ||
          !instrumentsReusable
        ) {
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
            throw new Error("Apply не подтверждён ответом или независимым чтением.");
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
          base = await readBrokerMonth(requestId);
          validateMonthReadback(base, month.id, account.id, source.document_sha256, requestId);
          if (
            accepted.accepted.source_digest !== base.accepted.source_digest ||
            accepted.accepted.projection_digest !== base.accepted.projection_digest
          )
            throw new Error("GET отличается от подтверждённого результата Apply.");
        }
      } else {
        validateMonthReadback(base, month.id, account.id, source.document_sha256);
      }
      if (!base) throw new Error("GET не подтвердил финансовую запись.");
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
      row.status = "partial";
      row.summary = `Оригинал сохранён; финансовый результат не удалось полностью проверить: ${error instanceof Error ? error.message : "ошибка обработки"}`;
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
          row.status = "partial";
          row.summary = `PDF не сверён: ${error instanceof Error ? error.message : "результат не подтверждён"}`;
        }
      }
    }
  }

  if (incomePdfs.length) {
    try {
      const refreshed = await readBrokerSources(month.id);
      for (const { row, outcome } of incomePdfs) {
        const saved = refreshed.items.find(
          (item) =>
            item.kind === "income_pdf" && item.document_sha256 === outcome?.item?.document_sha256,
        );
        row.status = saved?.state === "financial_data_accepted" ? "processed" : "partial";
        row.summary =
          saved?.state === "financial_data_accepted"
            ? `Депозитарный PDF сверён с ${saved.accepted_count ?? 0} денежными операциями.`
            : "Депозитарный PDF сохранён; его строки не подтвердились принятыми денежными операциями.";
      }
    } catch {
      for (const { row } of incomePdfs) {
        row.status = "partial";
        row.summary = "PDF сохранён, но независимое чтение сверки не завершилось.";
      }
    }
  }

  const failedCount = rows.filter((row) => row.status === "failed").length;
  const partialCount = rows.filter((row) => row.status === "partial").length;
  const processedCount = rows.filter((row) => row.status === "processed").length;
  const allCount = files.length;
  const allProcessed = allCount > 0 && processedCount === allCount;
  const nothingProcessed = processedCount === 0 && partialCount === 0;
  return {
    status: allProcessed ? "success" : nothingProcessed ? "failed" : "partial",
    title: allProcessed
      ? "Выписки успешно обработаны"
      : nothingProcessed
        ? "Не удалось обработать выписки"
        : "Выписки обработаны частично",
    summary: `${processedCount}/${allCount} файлов получили проверенный финансовый результат${failedCount ? `; ${failedCount} не сохранено` : ""}${partialCount ? `; ${partialCount} требуют разбора` : ""}.`,
    files: rows,
  };
}
