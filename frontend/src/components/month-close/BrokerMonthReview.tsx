import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";

import { listAccounts } from "../../api/accounts";
import {
  type BrokerMonthPreview,
  type BrokerMonthReadback,
  type InstrumentDecision,
  listBrokerMonths,
  previewBrokerMonth,
} from "../../api/brokerMonths";
import { formatApiError } from "../../api/client";
import { brokerFileIdentity } from "../../api/brokerSources";
import type { SourceIntake } from "../../api/sourceIntake";
import { getMonth } from "../../api/months";
import type { InstrumentLabel, MyBrokerDocument } from "../../api/mybrokerImport";
import { previewOriginalContext } from "../../api/mybrokerPreflight";
import { formatDate } from "../../lib/format";
import { moneyText } from "../../ui-v2/valueFormat";
import { queryKeys } from "../../queryClient";
import { Button, Panel, Table, Td, Th } from "../ui";
import { BrokerMoneyReview } from "./BrokerMoneyReview";
import { ActualPayoutReview } from "./ActualPayoutReview";
import styles from "./BrokerMonthReview.module.css";
import { BrokerMonthSummary, sourceTotal } from "./BrokerMonthSummary";
import { useBrokerOriginalSession } from "./brokerOriginalSession";
import { SourceIntakeJournal, useSourceIntakeRecovery } from "./SourceIntakeJournal";

function formatMoney(value: string | null | undefined) {
  return moneyText(value == null ? null : { amount: value, currency: "RUB" });
}

function SourceInventory({
  document,
  labels,
}: {
  document: MyBrokerDocument;
  labels?: InstrumentLabel[];
}) {
  const names = new Map(labels?.map((item) => [item.isin, item.short_name]));
  return (
    <div className={styles.stack}>
      <p>
        MyBroker · {formatDate(document.covered_from)} — {formatDate(document.covered_to)}.
        Начальная оценка относится к предыдущему дню, конечная — к последнему дню отчёта.
      </p>
      <p>
        Общая оценка источника, включая отдельный денежный остаток в рублях:{" "}
        {formatMoney(sourceTotal(document, "beginning"))} →{" "}
        {formatMoney(sourceTotal(document, "ending"))}. Это оценки брокера; полнота движений
        проверяется отдельно.
      </p>
      <Table>
        <caption>Позиции по исходному отчёту</caption>
        <thead>
          <tr>
            <Th>Бумага</Th>
            <Th numeric>Количество в начале</Th>
            <Th numeric>Количество в конце</Th>
            <Th numeric>Начальная оценка</Th>
            <Th numeric>Конечная оценка</Th>
          </tr>
        </thead>
        <tbody>
          {document.positions.map((p) => (
            <tr key={`${p.source_account}:${p.ordinal}`}>
              <Td>
                {names.get(p.isin) ?? "Без названия"}
                <br />
                <small>{p.isin}</small>
              </Td>
              <Td numeric>{p.beginning_actual_quantity ?? "Неизвестно"}</Td>
              <Td numeric>{p.actual_quantity}</Td>
              <Td numeric>{formatMoney(p.beginning_value ?? null)}</Td>
              <Td numeric>{formatMoney(p.ending_value ?? null)}</Td>
            </tr>
          ))}
        </tbody>
      </Table>
      <p>
        Отдельный денежный остаток в рублях:{" "}
        {formatMoney(document.rub_money?.[0]?.beginning_amount ?? null)} →{" "}
        {formatMoney(document.rub_money?.[0]?.ending_amount ?? null)}. Денежные проводки повторно в
        повторно не добавляются.
      </p>
      <p>
        Сделки: {document.trades.length}. Денежные строки: {document.money.length}. Себестоимость,
        налоги и НКД облигаций остаются неизвестными; точная доходность не подтверждена.
      </p>
      <details>
        <summary>Все исходные сделки ({document.trades.length})</summary>
        <Table aria-label="Все сделки источника">
          <thead>
            <tr>
              <Th>Строка</Th>
              <Th>Бумага</Th>
              <Th>Дата</Th>
              <Th>Количество</Th>
              <Th>Сумма источника</Th>
              <Th>Причины</Th>
            </tr>
          </thead>
          <tbody>
            {document.trades.map((trade) => (
              <tr key={`${trade.section}:${trade.ordinal}`}>
                <Td>
                  {trade.section} #{trade.ordinal + 1}
                </Td>
                <Td>
                  {names.get(trade.core.isin) ?? "Без названия"}
                  <br />
                  <small>{trade.core.isin}</small>
                </Td>
                <Td>{trade.core.trade_time}</Td>
                <Td>{trade.core.quantity}</Td>
                <Td>
                  {trade.core.trade_amount} {trade.core.currency}
                </Td>
                <Td>{trade.blockers.join(", ")}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      </details>
      <details>
        <summary>Все денежные строки и секции источника</summary>
        <Table>
          <caption>
            Денежные операции: полный состав, без автоматической классификации неизвестных строк
          </caption>
          <thead>
            <tr>
              <Th>Дата</Th>
              <Th>Строка</Th>
              <Th>Роль</Th>
              <Th numeric>Сумма</Th>
            </tr>
          </thead>
          <tbody>
            {document.money.map((m, index) => (
              <tr key={`${m.source_account}:${m.ordinal}`}>
                <Td>{m.date ? formatDate(m.date) : "Неизвестно"}</Td>
                <Td>{index + 1}</Td>
                <Td>
                  {m.kind === "unsupported"
                    ? "Не разобрано — требуется доказательство"
                    : m.kind === "settlement"
                      ? "Расчёты по сделке"
                      : "Комиссия по сделке"}
                </Td>
                <Td numeric>{moneyText({ amount: m.amount, currency: m.currency })}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
        <ul>
          {Object.entries(document.section_inventory).map(([section, count]) => (
            <li key={section}>
              {section}: {count}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}

function Exceptions({ codes }: { codes: string[] }) {
  if (!codes.length) return null;
  return (
    <div role="alert" className={styles.exceptions}>
      <p>Черновик неполный. Есть неразобранные движения или изменённые доказательства.</p>
      <details>
        <summary>Причины и недостающие доказательства</summary>
        <ul>
          {codes.map((code) => (
            <li key={code}>{code}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}

function AccountAliases({ preview }: { preview: BrokerMonthPreview }) {
  return (
    <Table aria-label="Привязки исходных счетов">
      <thead>
        <tr>
          <Th>Точный alias</Th>
          <Th>Происхождение</Th>
          <Th>Счёт в приложении</Th>
          <Th>Привязка</Th>
        </tr>
      </thead>
      <tbody>
        {preview.account_aliases.map((alias) => (
          <tr key={alias.identity}>
            <Td>{alias.identity}</Td>
            <Td>{alias.origins.join(", ")}</Td>
            <Td>
              {alias.target_name ?? "Неизвестен"} (#{alias.hermes_id})
            </Td>
            <Td>{alias.action === "reuse" ? "Существующая" : "Новая — требует подтверждения"}</Td>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}

export function brokerMonthQuery(monthId: number) {
  return {
    queryKey: ["broker-months", monthId],
    queryFn: async ({ signal }: { signal: AbortSignal }) => {
      const result = await listBrokerMonths(monthId, signal);
      if (
        !Array.isArray(result) ||
        result.some(
          (batch) =>
            batch.contract_version !== "broker_month_v1" || batch.reporting_month_id !== monthId,
        )
      )
        throw new Error("Сохранённые выписки месяца не подтверждены.");
      return result;
    },
  };
}

export function BrokerMonthReview({
  monthId,
  closed,
  intakeSelection,
  scopeBlocked = false,
  sourceAccount,
  onDirtyChange,
}: {
  monthId: number;
  closed: boolean;
  intakeSelection?: {
    id: number;
    file?: File;
    snapshot?: SourceIntake;
    replaceSourceIntakeId?: number;
    preserveDraft?: boolean;
    autoPreview?: boolean;
  } | null;
  onDirtyChange?: (dirty: boolean) => void;
  scopeBlocked?: boolean;
  sourceAccount?: string | null;
}) {
  const queryClient = useQueryClient();
  const { session, original } = useBrokerOriginalSession();
  const { file, accountId } = original;
  const accounts = useQuery({
    queryKey: queryKeys.accounts,
    queryFn: async ({ signal }) => {
      const result = await listAccounts(signal);
      if (!Array.isArray(result)) throw new Error("Список счетов не подтверждён.");
      return result;
    },
  });
  const batches = useQuery(brokerMonthQuery(monthId));
  const [preview, setPreview] = useState<BrokerMonthPreview | null>(null);
  const [previewEpoch, setPreviewEpoch] = useState<number | null>(null);
  const readback = original.confirmed;
  const confirmedRequestId = readback?.request_id;
  const [bindingsReviewed, setBindingsReviewed] = useState(false);
  const [cashReviewed, setCashReviewed] = useState(false);
  const [replacementReviewed, setReplacementReviewed] = useState(false);
  const cashReconciliation = preview?.cash_reconciliation;
  const [checking, setBusy] = useState(false);
  const busy = checking || original.busy;
  const { command: journalCommand } = useSourceIntakeRecovery();
  const journalPending = Boolean(journalCommand);
  const readOnly = closed || scopeBlocked || sourceAccount === null;
  const [error, setError] = useState<string | null>(null);
  const request = useRef<string | null>(null);
  const generation = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const invalidateReview = useCallback(() => {
    generation.current++;
    controller.current?.abort();
    setBusy(false);
    setPreview(null);
    setBindingsReviewed(false);
    setCashReviewed(false);
    setReplacementReviewed(false);
    setError(null);
    setNotice(null);
    request.current = null;
  }, []);
  // A context transition invalidates even A→B→A responses and consents.
  useLayoutEffect(() => {
    invalidateReview();
    session.context(monthId, closed);
    return () => {
      generation.current++;
      controller.current?.abort();
    };
  }, [monthId, closed, session, invalidateReview]);
  useEffect(() => {
    const keys = [
      "accounts",
      "instruments",
      "broker-identity-mappings",
      "cash-balances",
      "months",
      "month-close-workflow",
    ];
    const fingerprint = (data: unknown) => {
      if (data && typeof data === "object" && !Array.isArray(data) && "generated_at" in data) {
        const { generated_at: _readTime, ...facts } = data;
        return JSON.stringify(facts);
      }
      return JSON.stringify(data);
    };
    const fingerprints = new Map(
      queryClient
        .getQueryCache()
        .getAll()
        .filter((query) => keys.includes(String(query.queryKey[0])))
        .map((query) => [query.queryHash, fingerprint(query.state.data)]),
    );
    return queryClient.getQueryCache().subscribe((event) => {
      if (event.type !== "updated" || !keys.includes(String(event.query.queryKey[0]))) return;
      if (event.action.type === "invalidate") {
        invalidateReview();
        return;
      }
      if (event.action.type !== "success") return;
      const before = fingerprints.get(event.query.queryHash);
      const after = fingerprint(event.query.state.data);
      fingerprints.set(event.query.queryHash, after);
      // Identical background GETs (including only a new read timestamp) do not
      // erase a just-reviewed summary. Mutations, changed facts and ABA do.
      if (event.action.manual || (before !== undefined && before !== after)) invalidateReview();
    });
  }, [queryClient, invalidateReview]);

  async function inspect(
    original = file,
    selected = accountId,
    decisions: InstrumentDecision[] = session.snapshot().decisions,
  ) {
    if (!original || readOnly || journalPending || session.snapshot().pending) return;
    invalidateReview();
    const version = generation.current;
    const epoch = session.snapshot().epoch;
    const abort = new AbortController();
    controller.current = abort;
    const current = () =>
      generation.current === version && session.snapshot().epoch === epoch && !abort.signal.aborted;
    setBusy(true);
    try {
      let target = selected;
      if (!target) {
        const [context, month, available] = await Promise.all([
          previewOriginalContext(original, abort.signal),
          getMonth(monthId, abort.signal),
          listAccounts(abort.signal),
        ]);
        if (!current()) return;
        const end =
          Number.isInteger(month.year) &&
          Number.isInteger(month.month) &&
          month.month >= 1 &&
          month.month <= 12
            ? new Date(Date.UTC(month.year, month.month, 0)).toISOString().slice(0, 10)
            : "";
        if (
          month.id !== monthId ||
          month.status !== "draft" ||
          !end ||
          month.snapshot_date !== end ||
          context.coveredFrom !== `${end.slice(0, 7)}-01` ||
          context.coveredTo !== end
        ) {
          setNotice("Выбери выписку за весь открытый месяц или открой месяц, указанный в файле.");
          return;
        }
        if (!Array.isArray(available)) throw new Error("Список счетов не подтверждён.");
        const matches = available.filter(
          (a) =>
            a.id === context.accountId &&
            a.status === "active" &&
            ["brokerage", "iis"].includes(a.account_type),
        );
        if (!context.accountId || matches.length !== 1) {
          setNotice("Выбери брокерский счёт для этой выписки.");
          return;
        }
        target = String(context.accountId);
        session.identify(target);
      }
      const intent = {
        reporting_month_id: monthId,
        account_id: Number(target),
        ...(decisions.length ? { instrument_decisions: decisions } : {}),
        ...(intakeSelection?.replaceSourceIntakeId
          ? { replace_source_intake_id: intakeSelection.replaceSourceIntakeId }
          : {}),
      };
      const result = await previewBrokerMonth(original, intent, abort.signal);
      if (!current()) return;
      if (
        result.contract_version !== "broker_month_v1" ||
        result.reporting_month_id !== monthId ||
        result.account_id !== Number(target)
      )
        throw new Error("Сверка относится к другому счёту или месяцу.");
      if (
        sourceAccount &&
        ![result.document.filename_account, ...(result.document.source_accounts ?? [])].includes(
          sourceAccount,
        )
      )
        throw new Error("Оригинал не соответствует выбранному счёту источника месяца.");
      setPreviewEpoch(session.snapshot().epoch);
      // The preview endpoint does not echo replacement intent; retain it with
      // the reviewed plan so Apply uses the exact source slot the user saw.
      setPreview({ ...result, replace_source_intake_id: intent.replace_source_intake_id });
      request.current = crypto.randomUUID();
    } catch (e) {
      if (current()) {
        setError(formatApiError(e));
        setNotice("Проверь выбранный файл и счёт, затем повтори проверку.");
      }
    } finally {
      if (current()) setBusy(false);
    }
  }
  const autoCheck = useEffectEvent((selectedFile: File) => void inspect(selectedFile));
  const autoChecked = useRef<File | null>(null);
  useEffect(() => {
    if (
      !readOnly &&
      !journalPending &&
      !original.pending &&
      intakeSelection?.autoPreview &&
      file &&
      file === intakeSelection.file &&
      autoChecked.current !== file
    ) {
      autoChecked.current = file;
      autoCheck(file);
    }
  }, [file, intakeSelection, journalPending, original.pending, readOnly]);

  async function reselectOriginal(selectedFile: File) {
    if (readOnly || busy || journalPending || original.pending) return;
    invalidateReview();
    const version = generation.current;
    const epoch = session.snapshot().epoch;
    const current = () => version === generation.current && epoch === session.snapshot().epoch;
    setBusy(true);
    try {
      const expected = intakeSelection?.snapshot;
      if (expected) {
        const identity = await brokerFileIdentity(selectedFile);
        if (!current()) return;
        if (identity.document_sha256 !== expected.document_sha256) {
          setError(
            "Этот XML отличается от выбранной выписки. Выбери её оригинал или загрузи новую версию в разделе «Брокерские выписки» этого месяца.",
          );
          return;
        }
      }
      if (!current()) return;
      session.select(selectedFile, monthId, accountId);
      void inspect(selectedFile, accountId);
    } catch {
      if (current()) setError("Не удалось прочитать XML. Выбери файл ещё раз.");
    } finally {
      if (current()) setBusy(false);
    }
  }
  async function apply() {
    if (
      !file ||
      !preview?.can_apply ||
      busy ||
      readOnly ||
      journalPending ||
      !request.current ||
      previewEpoch !== session.snapshot().epoch
    )
      return;
    if (
      (preview.account_bindings.length && !bindingsReviewed) ||
      (cashReconciliation && !cashReviewed) ||
      (preview.replace_source_intake_id != null && !replacementReviewed)
    )
      return;
    setBindingsReviewed(false);
    setCashReviewed(false);
    setReplacementReviewed(false);
    setPreview(null);
    await session.start(
      preview,
      request.current,
      cashReconciliation?.balance_id,
      replacementReviewed ? preview.replace_source_intake_id : undefined,
    );
  }
  const currentBatches = batches.data ?? [];
  const saved = Array.from(
    [
      ...(readback && !currentBatches.some((batch) => batch.request_id === readback.request_id)
        ? [readback]
        : []),
      ...currentBatches,
    ]
      .reduce((accounts, batch) => {
        const prior = accounts.get(batch.account_id);
        accounts.set(batch.account_id, {
          ...batch,
          bookkeeping_ready: batch.bookkeeping_ready && (prior?.bookkeeping_ready ?? true),
          exceptions: [...new Set([...(prior?.exceptions ?? []), ...batch.exceptions])],
        });
        return accounts;
      }, new Map<number, BrokerMonthReadback>())
      .values(),
  ).filter(
    (batch) =>
      sourceAccount !== null &&
      (!sourceAccount ||
        [
          batch.accepted.document?.filename_account,
          ...(batch.accepted.document?.source_accounts ?? []),
        ].includes(sourceAccount)),
  );
  const guided = intakeSelection?.autoPreview !== undefined;
  const showOriginalForm = !(
    guided &&
    saved.length > 0 &&
    (intakeSelection.autoPreview === false || Boolean(confirmedRequestId))
  );
  const journal = (
    <SourceIntakeJournal
      onDirtyChange={onDirtyChange}
      intakeSelection={intakeSelection}
      sourceAccount={sourceAccount}
      monthId={monthId}
      closed={readOnly}
      disabled={busy || Boolean(original.pending)}
      preview={previewEpoch === original.epoch ? preview : null}
      receipts={saved}
      onChanged={() => {
        invalidateReview();
        session.invalidate();
      }}
      onReview={(decisions) => {
        session.invalidate();
        session.decide(decisions);
        void inspect(file, accountId, decisions);
      }}
    />
  );
  return (
    <Panel headingLevel={4} title="Проверка выписки">
      <div className={styles.stack}>
        <details>
          <summary>Подробнее о проверке выписки</summary>
          <p>
            Выбери исходный файл выписки: для известного счёта и точного месяца предварительная
            сверка появится автоматически. Проверь сводку и явно сохрани черновик месяца. После
            независимого чтения используй общую итоговую проверку и закрытие месяца.
          </p>
          <p>
            Полнота всего портфеля этим отчётом не подтверждается. Неразобранные движения остаются
            видимыми.
          </p>
        </details>
        {!readOnly && showOriginalForm ? (
          <>
            {!file && (
              <p>
                <a href={`/v2/close?month=${monthId}&panel=brokers`}>Загрузить в месяце…</a>
              </p>
            )}
            {(file || !intakeSelection) && (
              <label className={styles.field}>
                Брокерский счёт{" "}
                <select
                  aria-label="Брокерский счёт"
                  value={accountId}
                  disabled={original.busy || Boolean(original.pending) || journalPending}
                  onChange={(e) => {
                    const target = e.target.value;
                    session.select(file, monthId, target);
                    invalidateReview();
                    if (file && target) void inspect(file, target);
                  }}
                >
                  <option value="">Выбери счёт</option>
                  {accounts.data
                    ?.filter(
                      (a) => a.status === "active" && ["brokerage", "iis"].includes(a.account_type),
                    )
                    .map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                </select>
              </label>
            )}
            {file && (
              <Button
                type="button"
                onClick={() => void inspect()}
                disabled={!file || busy || original.pending != null || journalPending}
              >
                {busy ? "Проверяем…" : "Проверить изменения"}
              </Button>
            )}
          </>
        ) : readOnly ? (
          <p>
            {closed
              ? "Месяц закрыт. Доступно чтение сохранённого источника; импорт его не изменяет."
              : "Редактирование прежнего контекста заблокировано до подтверждения счёта и результата сохранения."}
          </p>
        ) : null}
        {accounts.error || batches.error ? (
          <p role="alert">
            Не удалось обновить состояние источников:{" "}
            {formatApiError(accounts.error ?? batches.error)}
          </p>
        ) : null}
        {file ? <p>Оригинал в текущем сеансе: {file.name}.</p> : null}
        {error || original.error ? <p role="alert">{error ?? original.error}</p> : null}
        {original.pending && !closed ? (
          <div className={styles.stack}>
            <p role="status">
              {original.pending.committed
                ? "Сохранение подтверждено сервером, независимое чтение не завершено — повторить чтение"
                : "Ответ сохранения не подтверждён. Сначала проверь результат по исходному запросу."}
            </p>
            <Button type="button" disabled={busy} onClick={() => void session.retryRead()}>
              Повторить чтение
            </Button>
            {!scopeBlocked &&
            !original.pending.committed &&
            original.pending.replayAllowed &&
            !busy ? (
              <Button type="button" onClick={() => void session.post()}>
                Повторить сохранение с прежним запросом
              </Button>
            ) : null}
          </div>
        ) : null}
        {notice ? <p role="status">{notice}</p> : null}
        {guided ? (
          <details open={journalPending || undefined}>
            <summary>Разбор бумаг и исходных данных</summary>
            {journal}
          </details>
        ) : (
          journal
        )}
        {preview &&
        previewEpoch === original.epoch &&
        !readOnly &&
        !original.pending &&
        !journalPending ? (
          <>
            <BrokerMonthSummary preview={preview} filename={file?.name ?? "Имя файла неизвестно"} />
            {preview.account_bindings.length ? (
              <>
                <AccountAliases preview={preview} />
                <label className={styles.review}>
                  <input
                    type="checkbox"
                    checked={bindingsReviewed}
                    disabled={busy || !preview.can_apply}
                    onChange={(e) => setBindingsReviewed(e.target.checked)}
                  />{" "}
                  Я подтверждаю, что номера договоров в таблице относятся к выбранному счёту.
                </label>
              </>
            ) : null}
            {preview.replace_source_intake_id != null ? (
              <>
                <p role="alert">
                  Замена предыдущей выписки №{preview.replace_source_intake_id} отзовёт её сделки и
                  удалит выплаты, принадлежащие только этой выписке.
                </p>
                <label className={styles.review}>
                  <input
                    type="checkbox"
                    checked={replacementReviewed}
                    disabled={busy || !preview.can_apply}
                    onChange={(e) => setReplacementReviewed(e.target.checked)}
                  />{" "}
                  Подтверждаю замену предыдущей выписки №{preview.replace_source_intake_id}.
                </label>
              </>
            ) : null}
            {cashReconciliation && (
              <label className={styles.review}>
                <input
                  type="checkbox"
                  checked={cashReviewed}
                  disabled={busy || !preview.can_apply}
                  onChange={(e) => setCashReviewed(e.target.checked)}
                />{" "}
                Заменить денежный остаток {formatMoney(cashReconciliation.recorded_amount)} на{" "}
                {formatMoney(cashReconciliation.statement_amount)} по выписке.
              </label>
            )}
            <Button
              type="button"
              variant={guided ? "primary" : "secondary"}
              onClick={() => void apply()}
              disabled={
                busy ||
                !preview.can_apply ||
                (preview.account_bindings.length > 0 && !bindingsReviewed) ||
                (cashReconciliation !== undefined && !cashReviewed) ||
                (preview.replace_source_intake_id != null && !replacementReviewed)
              }
            >
              Сохранить данные месяца
            </Button>
            <details>
              <summary>Полный состав источника и привязки</summary>
              <div className={styles.stack}>
                {!preview.account_bindings.length ? <AccountAliases preview={preview} /> : null}
                <SourceInventory document={preview.document} labels={preview.instrument_labels} />
              </div>
            </details>
          </>
        ) : saved.length ? (
          saved.map((previous) => {
            const payoutReview = (
              <ActualPayoutReview
                key={`payout:${previous.request_id}:${original.epoch}`}
                baseRequestId={previous.request_id}
                monthId={monthId}
                accountId={previous.account_id}
                closed={readOnly || journalPending}
              />
            );
            return (
              <div key={previous.account_id} className={styles.stack}>
                <p role="status">
                  {accounts.data?.find((account) => account.id === previous.account_id)?.name ??
                    `Счёт #${previous.account_id}`}{" "}
                  {confirmedRequestId === previous.request_id
                    ? "Сохранённый результат подтверждён независимым чтением."
                    : "Сохранённый источник месяца."}{" "}
                  {previous.bookkeeping_ready
                    ? "Выписка принята в месяц."
                    : "Проверь оставшиеся операции перед закрытием месяца."}
                </p>
                {previous.accepted.document && (
                  <details>
                    <summary>Подробности принятой выписки</summary>
                    <SourceInventory
                      document={previous.accepted.document}
                      labels={previous.instrument_labels}
                    />
                    <Exceptions codes={previous.exceptions} />
                  </details>
                )}
                {!previous.accepted.document && (
                  <p role="alert">
                    Исходные доказательства изменены. Сохранённая оценка не подтверждена.
                  </p>
                )}
                <BrokerMoneyReview
                  key={`${previous.request_id}:${original.epoch}`}
                  baseRequestId={previous.request_id}
                  monthId={monthId}
                  accountId={previous.account_id}
                  importId={previous.import_id}
                  closed={readOnly || journalPending}
                  guided={intakeSelection?.autoPreview !== undefined && !previous.bookkeeping_ready}
                  stored={previous.money_acceptance}
                  originalFile={
                    !readOnly && !journalPending ? session.candidate(previous) : undefined
                  }
                  sessionEpoch={original.epoch}
                />
                {guided ? (
                  <details>
                    <summary>Связать фактические выплаты с прогнозом</summary>
                    {payoutReview}
                  </details>
                ) : (
                  payoutReview
                )}
              </div>
            );
          })
        ) : null}
      </div>
    </Panel>
  );
}
