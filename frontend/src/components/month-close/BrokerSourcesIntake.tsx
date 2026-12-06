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
  readBrokerSources,
  uploadBrokerSources,
} from "../../api/brokerSources";
import { listInstruments } from "../../api/instruments";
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

function Issue({ issue }: { issue: BrokerSourceIssue }) {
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
  });
  const accounts = useQuery({
    queryKey: ["broker-source-pdf-accounts", month.id],
    queryFn: ({ signal }) => listAccounts(signal),
    enabled: true,
  });
  const mappings = useQuery({
    queryKey: ["broker-identity-mappings", "alfa_mybroker"],
    queryFn: ({ signal }) => listBrokerIdentityMappings("alfa_mybroker", signal),
  });
  const batches = useQuery(brokerMonthQuery(month.id));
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
        setWorkflow(
          await processBrokerMonthlyFiles(
            month,
            attempt.originals.map((original) => original.file),
            result,
            ack.results,
          ),
        );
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
  const fileCount = items.length;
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
              {workflow.files.map((item, index) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: File batch order is the upload request identity.
                <li key={`${index}:${item.name}`}>
                  <strong>{item.name}</strong> — {item.summary}
                  {!!item.confirmed?.length && (
                    <p>Подтверждено чтением: {item.confirmed.join("; ")}.</p>
                  )}
                  {item.unconfirmed && (
                    <p role="status">
                      Не подтверждено чтением: {item.unconfirmed}. Обнови месяц и выбери те же
                      исходные файлы снова, чтобы сверить сохранённый результат.
                    </p>
                  )}
                  {!!item.details?.length && (
                    <details>
                      <summary>Что требует разбора</summary>
                      <ul>
                        {item.details.map((detail) => (
                          <li key={detail}>{detail}</li>
                        ))}
                      </ul>
                    </details>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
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
          {incomePdfs.length > 0 && (
            <ul
              aria-label="Депозитарные отчёты о выплатах"
              className={workspaceStyles.statementFiles}
            >
              {incomePdfs.map((item) => (
                <li key={item.document_sha256}>
                  <strong>Депозитарный отчёт о выплатах</strong>
                  <span>
                    {item.state === "financial_data_accepted"
                      ? "Выплаты приняты"
                      : "Выплаты ждут проверки"}
                  </span>
                  {item.state !== "financial_data_accepted" && month.status !== "closed" && (
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={blocked || reviewDisabled}
                      onClick={() => review(item)}
                    >
                      Проверить выплаты
                    </Button>
                  )}
                </li>
              ))}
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
