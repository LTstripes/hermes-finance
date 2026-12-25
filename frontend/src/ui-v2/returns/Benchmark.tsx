import { skipToken, useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { listAccounts } from "../../api/accounts";
import {
  compareAccount,
  type Comparison,
  previewAccount,
  savedSeries,
  storeSeries,
  selectComparison,
  selectedComparison,
} from "../../api/benchmark";
import { ApiClientError, subscribeApiWrites } from "../../api/client";
import { Button } from "../../components/ui";
import { reasonCopy, UNAVAILABLE_REASON } from "../../lib/reasonCopy";
import { dateLabel, displayMetric, periodLabel, unavailable } from "./model";
import styles from "./Dashboard.module.css";

const example = `MARKET;Provider;v1;RUB;total_return;net;after_costs
date;level
2030-01-31;100
2030-06-03;104.2
2031-01-31;110`;
const roles = {
  opening: "На начало",
  closing: "На конец",
  contribution: "Пополнение",
  withdrawal: "Вывод",
};
function money(value: string | null, signed = false) {
  return displayMetric({ ...unavailable, value, unit: "kopecks" }, signed);
}
function rate(value: string | null) {
  return displayMetric({ ...unavailable, value, unit: "fraction" });
}
function accountProblem(codes: string[], start: string, end: string) {
  if (!codes.length) return null;
  if (codes.includes("account_unavailable"))
    return "Выбери брокерский счёт или ИИС, включённый в доходность.";
  if (codes.includes("unresolved_cutoff_trade"))
    return "На границе периода не подтверждены расчёты по сделке или поставка бумаг. Проверь даты расчётов и конец периода.";
  if (codes.includes("overlapping_trade_conflict"))
    return "Выписки расходятся в данных об одной сделке. Проверь отчёты за пересекающиеся даты.";
  if (codes.includes("repo_semantics_unsupported"))
    return "В периоде есть сделки РЕПО. Сравнение с индексом их пока не поддерживает.";
  if (codes.includes("overall_external_flows_incomplete"))
    return "Нет полной истории пополнений и выводов за период. Проверь выписки и разбор операций.";
  if (codes.includes("overall_small_unknown_assumed_internal"))
    return "В выписке есть нераспознанные операции меньше 100 ₽. Уточни их назначение.";
  if (codes.includes("currency_unsupported"))
    return "Нужно подтвердить, что все оценки и операции счёта в рублях.";
  if (codes.includes("overall_account_mapping_unproven"))
    return "Проверь привязку выписок к счёту.";
  if (codes.includes("overall_internal_transfer_unproven"))
    return "Нужно подтвердить перевод между счетами.";
  if (codes.includes("bond_valuation_basis_unknown"))
    return "Для облигаций не подтверждена стоимость с НКД. Проверь, включён ли накопленный купонный доход в оценку.";
  if (codes.includes("excluded_fee_basis"))
    return "Часть расходов исключена из результата счёта. Сравнение недоступно.";
  if (codes.includes("security_basis_unknown"))
    return "Не подтверждён сопоставимый состав позиций на границах периода.";
  if (codes.includes("source_period_inferred")) return "В выписке нет точных дат периода.";
  if (codes.some((c) => c.includes("opening")))
    return `Нет согласованной оценки бумаг и денег на ${dateLabel(start)}.`;
  if (codes.some((c) => c.includes("closing")))
    return `Нет согласованной оценки бумаг и денег на ${dateLabel(end)}.`;
  const { message } = reasonCopy(codes[0]);
  return message === UNAVAILABLE_REASON
    ? "Нужны подтверждённые оценки, состав счёта и все внешние движения за выбранный период."
    : message;
}
function problem(r: Comparison) {
  const codes = r.reason_codes;
  if (codes.includes("basis_mismatch"))
    return "У счёта учтены налоги и расходы. У индекса другая база, поэтому разницу и ставки не показываем.";
  if (codes.includes("missing_level"))
    return `Нет уровня индекса на ${dateLabel(r.blocked_date ?? "")}. Нужна точная дата, даже в выходной.`;
  if (codes.includes("insufficient_units"))
    return `На ${dateLabel(r.blocked_date ?? "")} для вывода не хватило бы денег в индексе.`;
  if (codes.length) return accountProblem(codes, r.start, r.end);
  const errors = [...r.actual_xirr_reasons, ...r.conditional_xirr_reasons];
  if (errors.includes("not_computable_xirr_root_ambiguity"))
    return "Для этих потоков XIRR неоднозначна.";
  if (errors.length) return "Не удалось определить надёжную ставку XIRR для этих потоков.";
  return null;
}

function Outcome({ value: r }: { value: Comparison }) {
  const message = problem(r);
  const adjusted = r.promo_adjustment_kopecks !== null && r.promo_adjustment_kopecks !== "0";
  return (
    <div aria-live="polite" className={styles.comparison}>
      <div className={styles.figures}>
        {r.actual_kopecks !== null && (
          <div className={styles.figure}>
            <h2>{adjusted ? "Счёт без подарка" : "Счёт на конец"}</h2>
            <strong>{money(r.adjusted_actual_kopecks)}</strong>
            {adjusted && (
              <small>
                На конец по выписке {money(r.actual_kopecks)} · поправка за подарок{" "}
                {money(r.promo_adjustment_kopecks, true)}
              </small>
            )}
            {r.actual_xirr !== null && <small>XIRR · {rate(r.actual_xirr)} годовых</small>}
          </div>
        )}
        {r.conditional_kopecks !== null && (
          <div className={styles.figure}>
            <h2>В индексе {r.series.identifier}</h2>
            <strong>{money(r.conditional_kopecks)}</strong>
            {r.conditional_xirr !== null && (
              <small>XIRR · {rate(r.conditional_xirr)} годовых</small>
            )}
          </div>
        )}
        {r.actual_minus_conditional_kopecks !== null && (
          <div className={styles.figure}>
            <h2>{adjusted ? "Счёт без подарка минус индекс" : "Счёт минус индекс"}</h2>
            <strong>{money(r.actual_minus_conditional_kopecks, true)}</strong>
          </div>
        )}
      </div>
      {message && <p className={styles.caveat}>{message}</p>}
      {r.short_period && (r.actual_xirr !== null || r.conditional_xirr !== null) && (
        <p>Приведено к году по короткому периоду. Это не прогноз.</p>
      )}
      <details>
        <summary>Условия и движения · {periodLabel(r)}</summary>
        <p>
          {r.series.identifier} · {r.series.source} · {r.series.version} · RUB ·{" "}
          {r.series.payouts === "net" ? "после налогов" : "до налогов"} ·{" "}
          {r.series.costs === "after_costs" ? "после расходов" : "до расходов"}.
        </p>
        <p>
          Начальную стоимость счёта и пополнения вкладываем в индекс, при выводе продаём доли. Берём
          уровень строго на дату оценки или движения. В один день сначала учитываем пополнения,
          потом выводы. Выплаты внутри счёта и индекса уже учтены. Ставки XIRR приведены к году из
          365 дней.
        </p>
        {r.observations.length > 0 && (
          <table>
            <thead>
              <tr>
                <th>Дата</th>
                <th>Счёт</th>
                <th>Сумма для инвестора</th>
                <th>Пункты индекса</th>
              </tr>
            </thead>
            <tbody>
              {r.observations.map((o, i) => (
                <tr key={o.event_date + o.role + String(i)}>
                  <td>{dateLabel(o.event_date)}</td>
                  <td>{roles[o.role]}</td>
                  <td>{money(o.investor_kopecks, true)}</td>
                  <td>{o.level ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </details>
      <Link to="/v2/data/files#files-exports-title">Включить сравнение в отчёт для AI</Link>
    </div>
  );
}

export function Benchmark({
  initialId,
  expanded = false,
}: {
  initialId?: number | null;
  expanded?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!expanded || !trigger.current) return;
    const root = trigger.current.closest("details");
    if (root) root.open = true;
    trigger.current.focus();
    trigger.current.scrollIntoView?.({ block: "start" });
  }, [expanded]);
  const accounts = useQuery({
    queryKey: ["benchmark-accounts"],
    queryFn: ({ signal }) => listAccounts(signal),
    enabled: open,
  });
  const available =
    accounts.data?.filter(
      (a) => a.include_in_returns && ["brokerage", "iis"].includes(a.account_type),
    ) ?? [];
  const previous = selectedComparison()?.selection;
  const [id, setId] = useState(initialId ?? previous?.account_id);
  const [start, setStart] = useState(previous?.start ?? "");
  const [end, setEnd] = useState(previous?.end ?? "");
  const [csv, setCsv] = useState(savedSeries);
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState("");
  const [result, setResult] = useState<Comparison | null>(null);
  const [busy, setBusy] = useState(false);
  const active = useRef<AbortController | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const account = available.find((a) => a.id === id);
  const [generation, setGeneration] = useState(0);
  const period =
    account && start && end && start < end && !csv && !file
      ? { account_id: account.id, start, end }
      : null;
  const preview = useQuery({
    queryKey: ["benchmark-preview", period, generation],
    queryFn: period ? ({ signal }) => previewAccount(period, signal) : skipToken,
    gcTime: 0,
  });
  const reset = useCallback(() => {
    active.current?.abort();
    setBusy(false);
    setResult(null);
    setError("");
    selectComparison(null);
  }, []);
  useEffect(() => {
    const invalidate = () => {
      reset();
      setGeneration((n) => n + 1);
      setCsv(savedSeries());
    };
    const unsubscribe = subscribeApiWrites(invalidate);
    const changed = () => {
      if (savedSeries() !== csv) invalidate();
    };
    window.addEventListener("storage", changed);
    return () => {
      active.current?.abort();
      unsubscribe();
      window.removeEventListener("storage", changed);
    };
  }, [reset, csv]);
  function clearFile() {
    if (input.current) input.current.value = "";
    setFile(null);
  }
  async function run() {
    if (!account) return;
    reset();
    const abort = new AbortController();
    active.current = abort;
    setBusy(true);
    try {
      if (file && file.size > 800000) {
        clearFile();
        setError("Нужен CSV до 800 КБ.");
        return;
      }
      const content = file ? await file.text() : csv;
      if (abort.signal.aborted) return;
      const body = { account_id: account.id, start, end, csv: content };
      const { comparison, revision } = await compareAccount(body, abort.signal);
      if (abort.signal.aborted) return;
      if (file) {
        storeSeries(content);
        setCsv(content);
        clearFile();
      }
      setResult(comparison);
      selectComparison({
        label:
          account.name + " · " + comparison.series.identifier + " · " + periodLabel(comparison),
        selection: { ...body, revision },
      });
    } catch (e) {
      if (abort.signal.aborted) return;
      setError(
        e instanceof ApiClientError && e.status === 422
          ? "Проверь формат CSV, тип полной доходности, валюту RUB и положительные уровни без повторов дат."
          : e instanceof ApiClientError
            ? "Сравнение не загрузилось. Попробуй ещё раз."
            : "Не удалось прочитать или сохранить файл в браузере.",
      );
      clearFile();
    } finally {
      if (!abort.signal.aborted) setBusy(false);
    }
  }
  return (
    <details
      className={styles.benchmark}
      onToggle={(e) => {
        if (e.currentTarget.open) setOpen(true);
      }}
    >
      <summary ref={trigger} id="benchmark">
        Сравнить счёт с индексом
      </summary>
      {open && (
        <div className={styles.comparison}>
          <p>
            Что дали бы те же пополнения и выводы, если бы деньги были вложены в индекс полной
            доходности?
          </p>
          {accounts.isError ? (
            <p role="alert">
              Не удалось загрузить счета.{" "}
              <button type="button" onClick={() => void accounts.refetch()}>
                Повторить
              </button>
            </p>
          ) : accounts.isPending ? (
            <p>Загружаем счета…</p>
          ) : !available.length ? (
            <p>Нужен брокерский счёт или ИИС, включённый в доходность.</p>
          ) : (
            <>
              <div className={styles.namesPanel}>
                <label>
                  Счёт для сравнения
                  <select
                    value={account?.id ?? ""}
                    onChange={(e) => {
                      reset();
                      setId(available.find((a) => String(a.id) === e.target.value)?.id);
                    }}
                  >
                    <option value="">Выбери счёт</option>
                    {available.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Начальная оценка
                  <input
                    type="date"
                    value={start}
                    onChange={(e) => {
                      reset();
                      setStart(e.target.value);
                    }}
                  />
                </label>
                <label>
                  Конечная оценка
                  <input
                    type="date"
                    value={end}
                    onChange={(e) => {
                      reset();
                      setEnd(e.target.value);
                    }}
                  />
                </label>
              </div>
              {start && end && start >= end && (
                <p role="alert">Конечная оценка должна быть позже начальной.</p>
              )}
              {period && (
                <p aria-live="polite">
                  {preview.isError ? (
                    <>
                      Не удалось проверить данные счёта.{" "}
                      <button type="button" onClick={() => void preview.refetch()}>
                        Повторить проверку
                      </button>
                    </>
                  ) : preview.isPending ? (
                    "Проверяем оценки и движения по счёту…"
                  ) : (
                    <>
                      {accountProblem(preview.data.reason_codes, start, end) ??
                        "Данных по счёту достаточно. В CSV нужны уровни индекса на даты оценок, пополнений и выводов."}
                      {preview.data.source && (
                        <>
                          {" "}
                          Дата {dateLabel(preview.data.source.event_date)} · выписка{" "}
                          {dateLabel(preview.data.source.statement_from)}–
                          {dateLabel(preview.data.source.statement_to)}.
                        </>
                      )}
                    </>
                  )}
                </p>
              )}
              <details>
                <summary>Формат CSV и пример</summary>
                <p>
                  Первая строка содержит код индекса, источник, версию, валюту, тип, учёт налогов и
                  расходов. Коды записывай латиницей без пробелов. Укажи net или gross для выплат
                  после или до налогов, after_costs или before_costs для уровня после или до
                  расходов. Для сравнения ставок нужны net и after_costs.
                </p>
                <pre>{example}</pre>
                <a
                  download="total-return.csv"
                  href={"data:text/csv;charset=utf-8," + encodeURIComponent(example)}
                >
                  Скачать пример CSV
                </a>
              </details>
              <div className={styles.namesPanel}>
                <label className={styles.seriesPicker}>
                  {file?.name ?? (csv ? "Заменить CSV" : "Выбрать CSV с уровнями индекса")}
                  <input
                    ref={input}
                    type="file"
                    accept=".csv"
                    onChange={(e) => {
                      reset();
                      setFile(e.target.files?.[0] ?? null);
                    }}
                  />
                </label>
                {csv && (
                  <button
                    className={styles.quiet}
                    type="button"
                    onClick={() => {
                      reset();
                      try {
                        storeSeries("");
                        setCsv("");
                        clearFile();
                      } catch {
                        setError("Не удалось удалить ряд из браузера.");
                      }
                    }}
                  >
                    Удалить ряд {csv.split(";", 1)[0]}
                  </button>
                )}
                <Button
                  variant="primary"
                  disabled={busy || !account || !start || !end || start >= end || (!file && !csv)}
                  onClick={() => void run()}
                >
                  {busy ? "Считаем…" : file ? "Загрузить и сравнить" : "Сравнить"}
                </Button>
              </div>
              <small>
                Ряд сохраняется в этом браузере после проверки файла. Для отчёта выбор счёта и дат
                действует до перезагрузки страницы.
              </small>
              {error && (
                <p role="alert">
                  {error}
                  {csv && " Сохранённый ряд не изменился."}
                </p>
              )}
              {result && account && <Outcome value={result} />}
            </>
          )}
        </div>
      )}
    </details>
  );
}
