import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { listAccounts } from "../api/accounts";
import {
  type AnnualDocument,
  type AnnualReport,
  type FactVersion,
  type Comparison,
  type TaxDocument,
  annualReport,
  saveDocument,
  withdrawAnnual,
} from "../api/annualTaxFacts";
import { ApiClientError } from "../api/client";
import type { Account } from "../api/types";
import { formatDate, formatMoney } from "../lib/format";
import { BENEFIT_STATUS_LABELS } from "../lib/labels";
import { normalizeMoneyInput } from "../lib/money";
import { AnnualChecks, AnnualImport, labels } from "./AnnualDocuments";
import { MonthNavigationGuard } from "./MonthNavigationGuard";
import { UiV2Panel } from "./UiV2Panel";
import styles from "./UiV2TaxIis.module.css";

const names = {
  contribution: "Взнос на ИИС",
  benefit: "Статус вычета",
  withheld: "Удержание налога",
  refund: "Возврат налога",
  gross: "Начислено",
  net: "На руки",
};
const coverage = { annual: "Весь год", partial: "Часть операций", payment: "Одна выплата" };

function value(field: Comparison["field"], raw: string | null) {
  if (raw === null) return "—";
  return field === "benefit" ? BENEFIT_STATUS_LABELS[raw] : formatMoney(raw);
}

function period(doc: TaxDocument) {
  return [
    coverage[doc.coverage],
    `${formatDate(doc.start)} – ${formatDate(doc.end)}`,
    doc.payment_date && `выплата ${formatDate(doc.payment_date)}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

function Versions({ history }: { history: FactVersion[] }) {
  return (
    <ol>
      {history.map(({ id, document: d }) => (
        <li key={id}>
          №{id} · {d.document_type} · {d.source} · {d.line} · {names[d.kind]} · {period(d)} ·{" "}
          {d.withdrawn ? "Отозвано" : value(d.kind, d.amount ?? d.status)}
        </li>
      ))}
    </ol>
  );
}

function Table({ report, edit }: { report: AnnualReport; edit: (version: FactVersion) => void }) {
  return (
    <>
      {report.rows.length === 0 ? (
        <p>
          За этот год нет поддерживаемых рублёвых записей по счёту. Можно добавить строку документа.
        </p>
      ) : (
        <div className={styles.tableWrap}>
          <table className={styles.factsTable} aria-label="Сверка по документам">
            <thead>
              <tr>
                <th>Реквизит</th>
                <th>Документ</th>
                <th>Запись Hermes</th>
                <th>Сверка</th>
              </tr>
            </thead>
            <tbody>
              {report.rows.map((row) => {
                const latest = row.history.at(-1);
                return (
                  <tr key={[row.field, row.reference, row.origin, latest?.id].join("|")}>
                    <th scope="row">{names[row.field]}</th>
                    <td>
                      <strong>{value(row.field, row.document)}</strong>
                      <small>{row.origin ?? "Нет документа"}</small>
                      {latest && (
                        <>
                          <small>Введено по документу · {period(latest.document)}</small>
                          <button
                            type="button"
                            className={styles.toolbarButton}
                            onClick={() => edit(latest)}
                          >
                            Исправить
                          </button>
                          {row.history.length > 1 && (
                            <details>
                              <summary>Версии</summary>
                              <Versions history={row.history} />
                            </details>
                          )}
                        </>
                      )}
                      {row.detail && (
                        <details>
                          <summary>Источник</summary>
                          {row.detail}
                        </details>
                      )}
                    </td>
                    <td>
                      <strong>{value(row.field, row.record)}</strong>
                      <small>{row.reference || "Нет связанной записи"}</small>
                    </td>
                    <td data-state={row.state}>
                      <strong>{labels[row.state]}</strong>
                      {row.state !== "match" && <small>{row.reason}</small>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {report.withdrawn.length > 0 && (
        <details>
          <summary>Отозванные строки</summary>
          {report.withdrawn.map((h) => (
            <div key={h[0].id}>
              <Versions history={h} />
              <button
                className={styles.toolbarButton}
                type="button"
                onClick={() => edit(h[h.length - 1])}
              >
                Восстановить или исправить
              </button>
            </div>
          ))}
        </details>
      )}
    </>
  );
}

function empty(year: number, iis: boolean): TaxDocument {
  return {
    source: "",
    document_type: "",
    line: "",
    start: `${year}-01-01`,
    end: `${year}-12-31`,
    kind: iis ? "contribution" : "withheld",
    coverage: "partial",
    currency: "RUB",
    amount: null,
    status: null,
    payment: null,
    payment_date: null,
    withdrawn: false,
  };
}

type Editor = { document: TaxDocument; original?: FactVersion };

function Reconciliation({ initialYear }: { initialYear: number }) {
  const [accounts, setAccounts] = useState<Account[]>();
  const [listFailed, setListFailed] = useState(false);
  const [accountId, setAccount] = useState<number>();
  const [yearText, setYear] = useState(String(initialYear));
  const year = Number(yearText);
  const valid = /^[0-9]{4}$/.test(yearText) && year >= 1900;
  const account = accounts?.find((a) => a.id === accountId);
  const iis = account?.account_type === "iis";
  const [report, setReport] = useState<AnnualReport>();
  const prior = useRef<Pick<AnnualReport, "account_id" | "tax_year" | "scope"> | null>(null);
  const [retry, setRetry] = useState<{ document: TaxDocument; id?: number }>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [editor, setEditor] = useState<Editor>();
  const [upload, setUpload] = useState<File>();
  const [guardUpload, setGuardUpload] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const uploadButton = useRef<HTMLButtonElement>(null);
  const uploaded = useRef(false);
  useEffect(() => {
    if (uploaded.current && !upload) uploadButton.current?.focus();
    uploaded.current = !!upload;
  }, [upload]);
  const [saving, setSaving] = useState(false);
  const add = useRef<HTMLButtonElement>(null);
  const first = useRef<HTMLInputElement>(null);
  const editing = !!editor;
  const wasEditing = useRef(false);
  useEffect(() => {
    if (editing) first.current?.focus();
    else if (wasEditing.current) add.current?.focus();
    wasEditing.current = editing;
  }, [editing]);
  const doc = editor?.document;
  const original = editor?.original;
  function change(patch: Partial<TaxDocument>) {
    if (editor && doc) setEditor({ ...editor, document: { ...doc, ...patch } });
  }
  const refreshAccounts = useCallback((reselect: boolean) => {
    setUpload(undefined);
    setEditor(undefined);
    setRetry(undefined);
    setReport(undefined);
    setAccounts(undefined);
    setListFailed(false);
    if (reselect) setAccount(0);
  }, []);
  useEffect(() => {
    if (accounts || listFailed) return;
    const controller = new AbortController();
    void listAccounts(controller.signal)
      .then((rows) => {
        if (controller.signal.aborted) return;
        const fresh = rows.filter(
          (a) => a.account_type === "iis" || a.account_type === "brokerage",
        );
        setAccounts(fresh);
        setAccount((id) =>
          id === undefined ? (fresh[0]?.id ?? 0) : fresh.some((a) => a.id === id) ? id : 0,
        );
      })
      .catch(() => {
        if (!controller.signal.aborted) setListFailed(true);
      });
    return () => controller.abort();
  }, [accounts, listFailed]);
  useEffect(() => {
    const controller = new AbortController();
    setReport(undefined);
    setError("");
    setNotice("");
    if (!accounts) return;
    if (!account || !accountId) {
      prior.current = null;
      if (accounts.length)
        setError("Сведения о счёте изменились. Старая форма закрыта. Выбери счёт снова.");
      return;
    }
    if (valid)
      void annualReport(accountId, year, controller.signal)
        .then((r) => {
          if (controller.signal.aborted) return;
          const previous = prior.current;
          const replaced =
            previous?.account_id === accountId &&
            previous.tax_year === year &&
            previous.scope !== r.scope;
          if (
            replaced ||
            r.account_name !== account.name ||
            r.account_type !== account.account_type
          ) {
            refreshAccounts(true);
            return;
          }
          prior.current = { account_id: accountId, tax_year: year, scope: r.scope };
          setReport(r);
        })
        .catch((err) => {
          if (controller.signal.aborted) return;
          if (err instanceof ApiClientError && err.status === 404) refreshAccounts(true);
          else setError("Не удалось загрузить сверку.");
        });
    return () => controller.abort();
  }, [accounts, account, accountId, year, valid, refreshAccounts]);
  function finishUpload(latest?: AnnualReport, status = "") {
    setUpload(undefined);
    if (latest) setReport(latest);
    setNotice(status);
  }
  async function withdraw(document: AnnualDocument) {
    if (!report || saving) return;
    setSaving(true);
    setError("");
    setNotice("");
    let accepted = false;
    try {
      await withdrawAnnual(report, document.id);
      accepted = true;
      const latest = await annualReport(report.account_id, report.tax_year);
      if (
        latest.scope !== report.scope ||
        latest.account_name !== report.account_name ||
        latest.account_type !== report.account_type
      ) {
        refreshAccounts(true);
        return;
      }
      if (!latest.annual || latest.annual.documents.some((row) => row.id === document.id))
        throw new Error();
      setReport(latest);
      setNotice(
        latest.annual.documents.some((row) => row.history?.some((v) => v.id === document.id))
          ? "После отзыва появилась новая версия документа. Показана актуальная сверка."
          : "Документ отозван. История версий сохранена.",
      );
    } catch (e) {
      if (
        e instanceof ApiClientError &&
        (e.status === 404 || e.code === "annual_tax_scope_changed")
      ) {
        refreshAccounts(true);
        return;
      }
      // Never offer a repeated withdrawal from a possibly stale document.
      setReport(undefined);
      setError(
        accepted
          ? "Отзыв принят. Не удалось обновить сверку. Нажми «Перечитать»."
          : e instanceof ApiClientError && e.status === 409
            ? "Документ изменился. Нажми «Перечитать», чтобы проверить последнюю версию."
            : "Не удалось подтвердить отзыв документа. Нажми «Перечитать».",
      );
    } finally {
      setSaving(false);
    }
  }
  function open(original?: FactVersion) {
    const document = original ? { ...original.document, withdrawn: false } : empty(year, iis);
    const stale = !!document.payment && !report?.payments[document.payment];
    if (stale) document.payment = null;
    setEditor({ document, original });
    setError(stale ? "Прежняя выплата недоступна. Выбери выплату заново или измени охват." : "");
    setNotice("");
  }
  function close() {
    setEditor(undefined);
    setRetry(undefined);
    setError("");
  }
  async function write(document: TaxDocument, acceptedId?: number) {
    if (!report || saving) return;
    setSaving(true);
    setError("");
    let id = acceptedId;
    try {
      // Acknowledged writes are final. Only a missing acknowledgement can replay the same intent.
      if (id === undefined) id = (await saveDocument(report, document, original?.id)).id;
      const latest = await annualReport(report.account_id, report.tax_year);
      if (latest.scope !== report.scope) {
        refreshAccounts(true);
        return;
      }
      const versions = [...latest.rows.map((r) => r.history), ...latest.withdrawn];
      const history = versions.find((h) =>
        h.some((v) => v.id === id && v.document.withdrawn === document.withdrawn),
      );
      if (!history) throw new Error();
      setReport(latest);
      close();
      if (history.at(-1)?.id !== id) {
        setError("После записи строка изменилась. Показана её последняя версия.");
        return;
      }
      setNotice(
        document.withdrawn
          ? "Строка отозвана."
          : original?.document.withdrawn
            ? "Строка восстановлена."
            : "Строка сохранена.",
      );
    } catch (err) {
      if (
        err instanceof ApiClientError &&
        (err.code === "annual_tax_scope_changed" || err.status === 404)
      ) {
        refreshAccounts(true);
        return;
      }
      if (id !== undefined) {
        setRetry({ document, id });
        setError(
          `${document.withdrawn ? "Отзыв принят." : original?.document.withdrawn ? "Восстановление принято." : "Строка сохранена."} Не удалось подтвердить текущую версию. Повтори проверку без новой записи.`,
        );
      } else if (!(err instanceof ApiClientError) || err.status === 0 || err.status >= 500) {
        setRetry({ document });
        setError("Ответ не получен. Можно повторить тот же запрос или перечитать данные.");
      } else {
        setRetry(undefined);
        setError(
          err.status === 409
            ? "Проверь период и выбранную выплату. Если строка уже есть или изменилась, перечитай сверку и исправь текущую версию."
            : "Сохранение не подтверждено. Проверь поля и повтори попытку.",
        );
      }
    } finally {
      setSaving(false);
    }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!doc || retry) return;
    const amount = doc.kind === "benefit" ? null : normalizeMoneyInput(doc.amount ?? "");
    if (doc.kind !== "benefit" && (!amount || amount.startsWith("-"))) {
      setError("Введи неотрицательную сумму с точностью до копейки.");
      return;
    }
    void write({ ...doc, amount });
  }
  const withdrawing = saving && !upload && !editor;
  return (
    <>
      <MonthNavigationGuard
        dirty={upload ? guardUpload : !!editor && retry?.id === undefined}
        pending={saving && (upload ? guardUpload : retry?.id === undefined)}
        onDiscard={() => {
          setUpload(undefined);
          setRetry(undefined);
          setEditor(undefined);
        }}
      />
      <div className={styles.factFields}>
        <label>
          Год сверки
          <input
            disabled={!!editor || !!upload || saving}
            type="number"
            min="1900"
            max="9999"
            value={yearText}
            onChange={(e) => setYear(e.target.value)}
          />
        </label>
        <label>
          Счёт для сверки
          <select
            disabled={!!editor || !!upload || saving || !accounts?.length}
            value={accountId ?? 0}
            onChange={(e) => setAccount(Number(e.target.value))}
          >
            {!account && <option value={0}>Выбери счёт</option>}
            {accounts?.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name} · {a.account_type === "iis" ? "ИИС" : "Брокерский"} №{a.id}
              </option>
            ))}
          </select>
        </label>
        {!editor && !upload && !saving && (
          <>
            <button
              type="button"
              className={styles.toolbarButton}
              disabled={!accounts && !listFailed}
              onClick={() => refreshAccounts(false)}
            >
              Перечитать
            </button>
            {report?.annual && (
              <>
                <input
                  ref={picker}
                  hidden
                  type="file"
                  aria-label="Годовой документ Альфы"
                  accept={iis ? ".xml" : ".xml,.pdf"}
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    e.target.value = "";
                    if (!file) return;
                    setError("");
                    setNotice("");
                    setUpload(file);
                    setGuardUpload(true);
                  }}
                />
                <button
                  ref={uploadButton}
                  type="button"
                  className={styles.toolbarButton}
                  onClick={() => picker.current?.click()}
                >
                  Загрузить документ Альфы
                </button>
              </>
            )}
            {report && (
              <button
                ref={add}
                type="button"
                className={styles.toolbarButton}
                onClick={() => open()}
              >
                Добавить строку документа
              </button>
            )}
          </>
        )}
      </div>
      {listFailed ? (
        <p role="alert">Не удалось получить счета. Нажми «Перечитать».</p>
      ) : !accounts ? (
        <p role="status">Загружаю счета…</p>
      ) : !accounts.length ? (
        <p>В справочнике пока нет брокерских счетов или ИИС.</p>
      ) : !valid ? (
        <p role="alert">Введи год от 1900 до 9999.</p>
      ) : !report && !error ? (
        <p role="status">Загружаю сверку…</p>
      ) : null}
      {notice && <p role="status">{notice}</p>}
      {withdrawing && <p role="status">Отзываю документ и обновляю сверку…</p>}
      {report && upload && (
        <AnnualImport
          report={report}
          file={upload}
          saving={saving}
          setSaving={setSaving}
          guard={setGuardUpload}
          finish={finishUpload}
          refresh={refreshAccounts}
        />
      )}
      {report && doc && (
        <form onSubmit={submit}>
          <fieldset disabled={saving || !!retry} className={styles.factFields}>
            <legend>{original ? "Исправление строки" : "Введено по документу"}</legend>
            <label>
              Тип документа
              <input
                ref={first}
                required
                maxLength={80}
                placeholder="Справка"
                value={doc.document_type}
                onChange={(e) => change({ document_type: e.target.value })}
              />
            </label>
            <label>
              Источник и номер документа
              <input
                readOnly={!!original}
                required
                maxLength={100}
                placeholder="Организация, № и дата"
                value={doc.source}
                onChange={(e) => change({ source: e.target.value })}
              />
            </label>
            <label>
              Раздел или строка
              <input
                required
                readOnly={!!original}
                maxLength={80}
                value={doc.line}
                onChange={(e) => change({ line: e.target.value })}
              />
            </label>
            <label>
              Реквизит
              <select
                disabled={!!original}
                value={doc.kind}
                onChange={(e) =>
                  change({
                    kind: e.target.value as TaxDocument["kind"],
                    amount: null,
                    status: null,
                    payment: null,
                    payment_date: null,
                    coverage: "partial",
                  })
                }
              >
                {(iis || original) && (
                  <>
                    <option value="contribution">Взнос на ИИС</option>
                    <option value="benefit">Статус вычета типа А</option>
                  </>
                )}
                <option value="withheld">Удержание налога</option>
                <option value="refund">Возврат налога</option>
              </select>
            </label>
            <label>
              Охват
              <select
                value={doc.coverage}
                onChange={(e) =>
                  change({
                    coverage: e.target.value as TaxDocument["coverage"],
                    payment: null,
                    payment_date: null,
                  })
                }
              >
                <option value="partial">Часть операций</option>
                <option value="annual">Весь год</option>
                {doc.kind === "withheld" &&
                  (Object.keys(report.payments).length > 0 || doc.coverage === "payment") && (
                    <option value="payment">Одна выплата</option>
                  )}
              </select>
            </label>
            <label>
              Период с
              <input
                required
                type="date"
                value={doc.start}
                onChange={(e) => change({ start: e.target.value })}
              />
            </label>
            <label>
              Период по
              <input
                required
                type="date"
                value={doc.end}
                min={doc.start}
                onChange={(e) => change({ end: e.target.value })}
              />
            </label>
            {doc.coverage === "payment" && (
              <>
                <label>
                  Дата выплаты в документе
                  <input
                    type="date"
                    required
                    min={doc.start}
                    max={doc.end}
                    value={doc.payment_date ?? ""}
                    onChange={(e) => change({ payment_date: e.target.value })}
                  />
                </label>
                <label>
                  Та же выплата в Hermes
                  <select
                    required
                    value={doc.payment ?? ""}
                    onChange={(e) => change({ payment: e.target.value })}
                  >
                    <option value="">Выбери выплату</option>
                    {Object.entries(report.payments).map(([key, title]) => (
                      <option key={key} value={key}>
                        {title}
                      </option>
                    ))}
                  </select>
                </label>
              </>
            )}
            {doc.kind === "benefit" ? (
              <label>
                Статус по документу
                <select
                  required
                  value={doc.status ?? ""}
                  onChange={(e) => change({ status: e.target.value })}
                >
                  <option value="">Выбери статус</option>
                  {Object.entries(BENEFIT_STATUS_LABELS).map(([key, label]) => (
                    <option key={key} value={key}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <label>
                Сумма по документу, ₽
                <input
                  required
                  inputMode="decimal"
                  maxLength={22}
                  value={doc.amount ?? ""}
                  onChange={(e) => change({ amount: e.target.value })}
                />
              </label>
            )}
            {!retry && (
              <>
                <button className={styles.toolbarButton} type="submit">
                  {saving ? "Сохраняю…" : "Сохранить строку"}
                </button>
                <button className={styles.toolbarButton} type="button" onClick={close}>
                  Отмена
                </button>
                {original && !original.document.withdrawn && (
                  <button
                    type="button"
                    className={styles.toolbarButton}
                    onClick={() => {
                      if (window.confirm("Отозвать строку? Она останется в истории."))
                        void write({ ...original.document, withdrawn: true });
                    }}
                  >
                    Отозвать строку
                  </button>
                )}
              </>
            )}
          </fieldset>
        </form>
      )}
      {error && <p role="alert">{error}</p>}
      {retry && (
        <div className={styles.factFields}>
          <button
            type="button"
            className={styles.toolbarButton}
            disabled={saving}
            onClick={() => void write(retry.document, retry.id)}
          >
            {retry.id !== undefined
              ? "Повторить проверку"
              : retry.document.withdrawn
                ? "Повторить отзыв"
                : "Повторить сохранение"}
          </button>
          <button
            type="button"
            className={styles.toolbarButton}
            disabled={saving}
            onClick={() => {
              if (
                retry.id === undefined &&
                !window.confirm(
                  "Ответ не получен. Изменение могло сохраниться. Черновик будет сброшен, даже если перечитать данные не удастся. Отменить ввод и перечитать?",
                )
              )
                return;
              refreshAccounts(false);
            }}
          >
            {retry.id === undefined ? "Отменить ввод и перечитать" : "Перечитать"}
          </button>
        </div>
      )}
      {report && !editor && !upload && !saving && (
        <>
          {report.annual && (
            <AnnualChecks report={report} annual={report.annual} withdraw={withdraw} />
          )}
          {report.annual && (report.annual.checks.length || report.annual.documents.length) ? (
            (report.rows.length > 0 || report.withdrawn.length > 0) && (
              <details className={styles.annualMore}>
                <summary>Отдельные записи и ручная сверка</summary>
                <Table report={report} edit={open} />
              </details>
            )
          ) : (
            <Table report={report} edit={open} />
          )}
        </>
      )}
    </>
  );
}

export function AnnualTaxFacts({ year }: { year: number }) {
  const [open, setOpen] = useState(false);
  return (
    <UiV2Panel
      eyebrow="По документам"
      title="Годовая сверка"
      id="annual-tax-facts"
      testIdPrefix="tax-iis"
      wide
      action={
        !open && (
          <button type="button" className={styles.toolbarButton} onClick={() => setOpen(true)}>
            Открыть сверку
          </button>
        )
      }
    >
      <p className={styles.nonAggregateNote}>
        Сравни взносы, вычеты и выплаты по счёту с документами. Расхождение между источниками не
        определяет налог к уплате.
      </p>
      {open && <Reconciliation initialYear={year} />}
    </UiV2Panel>
  );
}
