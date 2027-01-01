import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { apiMultipart } from "../api/client";
import { Button } from "../components/ui";
import { formatDate, formatMoney } from "../lib/format";
import { useIntake } from "./IntakeFiles";
import { ValuationChecks, type Valuations } from "./ValuationChecks";
import styles from "./MonthIntake.module.css";

type Amount = string | null;
type Range = [string, string];
type Paper = {
  file: number;
  source?: string;
  status: string;
  duplicate_of?: number;
  added?: number;
  changed?: number;
  removed?: number;
  review?: number;
  delta?: Amount;
  control?: {
    bank: string;
    ledger: string;
    difference: string;
    page: number;
    operation: number;
  } | null;
};
type Account = {
  ref: string;
  last4: string | null;
  kind: string;
  source: string;
  basis: string;
  files: { file: number; period: Range; status: string; issue?: string | null }[];
  saved: { status: string; period: Range; issue?: string | null }[];
  gaps: Range[];
  overlaps: Range[];
};
type Diary = { known: Amount; total: Amount; pending: number; unresolved: boolean };
type Credit = {
  day: string | null;
  amount: string;
  posted?: string | null;
  bank?: string;
  payroll_unknown?: boolean;
  counted?: boolean;
  copied?: boolean;
};
type Income = {
  kind: string;
  bank: Credit[];
  recorded: Credit[];
  bank_total: Amount;
  comparison_total: Amount;
  saved_total: Amount;
  matches: boolean | null;
};
type Check = {
  name?: string;
  count?: number;
  kind: string;
  source: string;
  day: string;
  due?: string;
  observed?: string;
  amount?: Amount;
  actual?: Amount;
  state: string;
  account_id?: number;
};
type Review = {
  month_id: number;
  month: string;
  closed: boolean;
  revision: string;
  documents: Paper[];
  accounts: Account[];
  not_seen: string[];
  before: Diary;
  after: Diary;
  report: { total: Amount; basis: string; changed: boolean; partial: boolean | null };
  rate: string;
  checks: Check[];
  valuations?: Valuations | null;
  incomes: Income[];
};
const words: Record<string, string> = {
  alfa_csv: "Альфа · CSV",
  sber_pdf: "Сбер · PDF",
  mybroker_xml: "Брокер · XML",
  investment_pdf: "Инвестиционный PDF",
  manual_md: "Наличные",
  iis: "ИИС",
  brokerage: "Брокерский",
  found: "найден",
  new: "к загрузке",
  changed: "файл изменился",
  replacement: "замена",
  accepted: "принят",
  saved: "сохранён",
  source_only: "есть оригинал",
  continue: "продолжить сверку",
  current: "уже загружен",
  needs_review: "нужно решение",
  outside_month: "другой месяц",
  duplicate: "копия",
  overlaps_saved: "есть пересечение",
  conflict: "пересекается с другим файлом",
  check_source: "сверить период и источник",
  stale: "устарел",
  superseded: "заменён",
  closing_mismatch: "остаток в шапке расходится",
  sber_balance: "нарушена сверка операций Сбера",
  sber_format: "проверь формат и страницы Сбера",
  broker_header_error: "ошибка в заголовке банка, запроси новый XML",
  invalid_xml: "проверь исходный XML и его период",
  preview_failed: "проверь операции в дневнике",
  operation_dates_only: "известны только даты операций",
  period_mismatch: "не совпал период",
  no_month_rows: "нет операций в месяце",
  unknown_format: "неизвестный формат",
  salary: "Зарплата",
  advance: "Аванс",
  vacation: "Отпускные",
  bonus: "Премии",
  cashback: "Кэшбэк",
  side_income: "Подработка",
  other: "Другие доходы",
  settlement: "Поставка бумаг",
  principal: "Возврат тела вклада",
  pending: "Покупка в обработке",
  refund: "Возможный возврат",
  payout: "Выплата по бумаге",
  due: "проверь, наступил срок",
  candidate: "найдено возможное совпадение",
  review: "сверь варианты",
  preview: "найдена поставка в новом файле",
};
const label = (code: string) => words[code] ?? "проверь оригинал";
const dates = ([a, b]: Range) => (a === b ? formatDate(a) : formatDate(a) + " — " + formatDate(b));
const sourceLink = (r: Review, s: string) =>
  s === "sber_pdf" || s === "alfa_csv" || s === "manual_md"
    ? "/v2/spending/import?month=" + r.month
    : "/v2/close?month=" +
      r.month_id +
      "&panel=" +
      (s === "assets" ? "assets#saving-renewals" : s === "payouts" ? "payouts" : "brokers");

function DiaryFigure({ title, value }: { title: string; value: Diary }) {
  const partial = value.known !== null && (value.unresolved || value.total === null);
  return (
    <div>
      <dt>{title}</dt>
      <dd>{formatMoney(value.total ?? value.known)}</dd>
      {partial && <small>Известная часть</small>}
      {value.pending > 0 && <small>В обработке · {value.pending}</small>}
    </div>
  );
}
function Credits({ group }: { group: Income }) {
  return (
    <details>
      <summary>
        <b>{label(group.kind)}</b> · по выпискам {formatMoney(group.bank_total)} · записано{" "}
        {formatMoney(group.saved_total)}
        {group.matches === false && " · проверить разницу"}
      </summary>
      {group.kind === "salary" && group.comparison_total !== group.bank_total && (
        <p>С авансом и отпускными по выписке {formatMoney(group.comparison_total)}</p>
      )}
      {[...group.bank, ...group.recorded].map((c, i) => (
        <p key={[c.bank, c.day, c.amount, i].join("_")}>
          {c.bank ? label(c.bank) : "В отчёте"} · {formatDate(c.day, { empty: "без даты" })} ·{" "}
          {formatMoney(c.amount)}
          {c.posted && c.posted !== c.day && " · проводка " + formatDate(c.posted)}
          {c.payroll_unknown && " · известна только сумма на руки"}
          {c.copied ? " · шаблон" : c.counted === false ? " · вне итога" : ""}
        </p>
      ))}
    </details>
  );
}

const isBroker = (p: Paper) => p.source === "mybroker_xml" || p.source === "investment_pdf";
const ready = (p: Paper) => ["new", "replacement", "continue", "preview_failed"].includes(p.status);
function Detail({ data, files }: { data: Review; files: File[] }) {
  const current = data.documents.filter(
    (p) => (p.status === "current" && !isBroker(p)) || p.status === "duplicate",
  );
  const pending = data.documents.filter((p) => !current.includes(p));
  const brokers = data.documents.filter((p) => isBroker(p) && (ready(p) || p.status === "current"));
  const render = (p: Paper) => (
    <div className={styles.file} key={p.file}>
      <div>
        <strong>{p.source ? label(p.source) : "Файл " + p.file}</strong> · {label(p.status)}{" "}
        {p.duplicate_of ? " №" + p.duplicate_of : ""}
        <small>
          №{p.file} · {files[p.file - 1]?.name}
        </small>
        {p.added != null && (
          <small>
            Добавлено {p.added} · изменено {p.changed} · исчезло {p.removed}
            {p.delta != null ? " · изменение расходов " + formatMoney(p.delta) : ""}
            {p.review ? " · решений для сверки " + p.review : ""}
          </small>
        )}
        {p.control && (
          <p className={styles.warn}>
            Банк указал {formatMoney(p.control.bank)}, по операциям {formatMoney(p.control.ledger)}.
            Разница {formatMoney(p.control.difference)}. Страница {p.control.page}, операция{" "}
            {p.control.operation}. Для частичного учёта нужно отдельное подтверждение.
          </p>
        )}
      </div>
      {p.source && ready(p) && !isBroker(p) && !data.closed && (
        <Link state={{ intake: data.revision, file: p.file }} to={sourceLink(data, p.source)}>
          Проверить в дневнике →
        </Link>
      )}
    </div>
  );
  return (
    <>
      <dl className={styles.figures}>
        <div>
          <dt>Расходы в отчёте</dt>
          <dd>{formatMoney(data.report.total)}</dd>
          <small>
            {data.report.basis === "diary" ? "Дневник" : "Ручные строки"}
            {data.report.changed ? " · есть изменения" : ""}
            {data.report.partial ? " · частично" : ""}
          </small>
        </div>
        <DiaryFigure value={data.before} title="Текущий дневник" />
        <DiaryFigure value={data.after} title="По предложению" />
      </dl>
      <p className={styles.note}>
        {data.closed
          ? "Месяц закрыт. Доступно только сравнение."
          : "Проверка ничего не сохраняет. В предложении учтены только разобранные файлы без конфликтов. Сохраняй изменения в каждом разделе отдельно."}
      </p>
      {pending.filter((p) => !brokers.includes(p)).map(render)}
      {brokers.length > 0 && (
        <div className={styles.file}>
          <details>
            <summary>
              Брокерские выписки · XML {brokers.filter((p) => p.source === "mybroker_xml").length} ·
              PDF {brokers.filter((p) => p.source === "investment_pdf").length}
            </summary>
            {brokers.map(render)}
          </details>
          {!data.closed && (
            <Link
              to={sourceLink(data, "brokers")}
              state={{ intake: data.revision, file: brokers[0].file }}
            >
              Сверить комплект →
            </Link>
          )}
        </div>
      )}
      {current.length > 0 && (
        <details>
          <summary>Загруженные файлы и копии · {current.length}</summary>
          {current.map(render)}
        </details>
      )}
      {data.not_seen.length > 0 && (
        <p className={styles.warn}>
          Нет подтверждённого периода · {data.not_seen.map(label).join(", ")}. Добавь недостающее,
          если такие счета были.
        </p>
      )}
      {data.accounts.length > 0 && (
        <details>
          <summary>Счета и периоды · {data.accounts.length}</summary>
          {data.accounts.map((a) => (
            <div key={a.ref + a.source} className={styles.block}>
              <b>
                {label(a.source)} {["brokerage", "iis"].includes(a.kind) ? label(a.kind) : ""} ·{" "}
                {a.last4 ? "•• " + a.last4 : a.ref}
              </b>
              {a.basis === "previous_only" && " · был в прошлом месяце, проверь участие"}
              {a.files.map((f) => (
                <small key={f.file}>
                  №{f.file} · {dates(f.period)} · {label(f.status)}
                  {f.issue ? " · " + label(f.issue) : ""}
                </small>
              ))}
              {a.saved
                .filter((r) => r.status !== "superseded")
                .map((f, i) => (
                  <small key={[dates(f.period), f.status, i].join("_")}>
                    В Finance · {dates(f.period)} · {label(f.status)}
                    {f.issue ? " · " + label(f.issue) : ""}
                  </small>
                ))}
              {a.gaps.length > 0 && <small>Не подтверждено · {a.gaps.map(dates).join(", ")}</small>}
              {a.overlaps.length > 0 && (
                <small>Пересечение · {a.overlaps.map(dates).join(", ")}</small>
              )}
            </div>
          ))}
          <p>
            Загрузка в дневник сама по себе не меняет расходы в отчёте. Для исходных документов
            брокера отдельно проверяются позиции и выплаты.
          </p>
          <Link to={sourceLink(data, "brokers")}>Учёт брокерских выписок</Link>
          <p>
            Точная доходность по сохранённым выпискам ·{" "}
            {data.rate === "confirmed"
              ? "проверена"
              : data.rate === "confirm"
                ? "ждёт подтверждения"
                : "пока не подтверждена"}
            . Закрытию это не мешает.
          </p>
        </details>
      )}
      {data.valuations && <ValuationChecks data={data.valuations} />}
      {data.incomes.length > 0 && (
        <section>
          <h3>Сверка доходов</h3>
          <p className={styles.note}>
            Распознанные зачисления и выплаты в отчёте показаны отдельно. Совпадение сумм не
            добавляет доход. Прочерк означает, что данных нет.
          </p>
          {data.incomes.map((g) => (
            <Credits group={g} key={g.kind} />
          ))}
          <Link to={"/v2/close?month=" + data.month_id + "&panel=income"}>Открыть доходы →</Link>
        </section>
      )}
      {data.checks.length > 0 && (
        <section>
          <h3>Что перешло с прошлого месяца</h3>
          {data.checks.map((c, i) => (
            <p key={[c.kind, c.day, c.due, i].join("_")}>
              <Link
                to={
                  c.kind === "pending"
                    ? "/v2/spending/import?month=" + c.day.slice(0, 7) + "&review=1"
                    : sourceLink(data, c.source)
                }
              >
                {label(c.kind)}
              </Link>
              {c.name && " · " + c.name}
              {c.count && c.count > 1 ? " · выплат " + c.count : ""}
              {c.account_id && " · счёт №" + c.account_id} · {formatDate(c.day)}
              {c.amount != null && " · " + formatMoney(c.amount)}
              {c.due && " · ожидалось " + formatDate(c.due)} · {label(c.state)}
              {c.observed && " · " + formatDate(c.observed)}
              {c.actual != null && " · " + formatMoney(c.actual)}
            </p>
          ))}
          <small>Эти вопросы не меняют денежные итоги.</small>
        </section>
      )}
      <div className={styles.tools}>
        <Link to={sourceLink(data, "assets")}>Вклады и накопления →</Link>
        <Link to={"/v2/close?month=" + data.month_id + "&panel=budget"}>Расходы в отчёте →</Link>
      </div>
    </>
  );
}

export function MonthIntake({ id, month, closed }: { id: number; month: string; closed: boolean }) {
  const { selection, set } = useIntake();
  const [initial] = useState(() =>
    selection?.id === id && selection.month === month ? selection : null,
  );
  const [files, setFiles] = useState<File[]>(initial?.files ?? []);
  const [data, setData] = useState<Review | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const job = useRef<AbortController | null>(null);
  const folder = useRef<HTMLInputElement>(null);
  const select = useRef<HTMLInputElement>(null);
  useEffect(() => {
    folder.current?.setAttribute("webkitdirectory", "");
    return () => job.current?.abort();
  }, []);
  async function read(next: File[], skipped = 0) {
    job.current?.abort();
    const controller = new AbortController();
    job.current = controller;
    const previous = data;
    setError("");
    setData(null);
    setBusy(true);
    set(null);
    setFiles(next);
    setNotice("");
    const body = new FormData();
    for (const file of next) body.append("files", file, file.name);
    try {
      const value = await apiMultipart<Review>(
        "/api/months/" + id + "/intake/preview",
        body,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      if (value.month_id !== id || value.month !== month || value.closed !== closed)
        throw new Error();
      setData(value);
      set(
        next.length
          ? {
              id,
              month,
              files: next,
              revision: value.revision,
              kinds: Object.fromEntries(
                value.documents.filter(ready).map((p) => [p.file, p.source ?? ""]),
              ),
              broker: value.documents
                .filter((p) => isBroker(p) && (ready(p) || p.status === "current"))
                .map((p) => p.file),
            }
          : null,
      );
      setNotice(
        [
          previous &&
            (previous.revision === value.revision
              ? "Изменений нет."
              : "Предыдущая сверка устарела. Ниже свежие данные."),
          skipped ? "Пропущено файлов других форматов и из подпапок · " + skipped : "",
        ]
          .filter(Boolean)
          .join(" "),
      );
    } catch (e) {
      if (!controller.signal.aborted)
        setError(
          e instanceof Error && "status" in e && e.status === 413
            ? "Комплект слишком большой. Выбери меньше файлов."
            : "Не удалось сверить комплект. Обнови месяц или повтори проверку.",
        );
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  const restore = useRef(read);
  useEffect(() => {
    if (initial) void restore.current(initial.files);
  }, [initial]);
  function choose(input: HTMLInputElement) {
    const all = Array.from(input.files ?? []);
    input.value = "";
    if (!all.length) return;
    set(null);
    const selected = all.filter(
      (f) =>
        /\.(pdf|xml|csv|md)$/i.test(f.name) && (f.webkitRelativePath ?? "").split("/").length <= 2,
    );
    if (!selected.length) {
      job.current?.abort();
      setBusy(false);
      setData(null);
      setFiles([]);
      setError("Нет выписок поддерживаемых форматов.");
      return;
    }
    // Chromium otherwise puts the relative directory in multipart filenames,
    // breaking the broker's exact document-name receipt on the next screen.
    const originals = selected.map((f) =>
      f.webkitRelativePath
        ? new File([f], f.name, { type: f.type, lastModified: f.lastModified })
        : f,
    );
    void read(originals, all.length - selected.length);
  }
  return (
    <details className={styles.wrap} open={initial !== null || undefined}>
      <summary>
        Сверить выписки за месяц <span>· без записи</span>
      </summary>
      <p>
        Выбери папку или несколько файлов. Finance проверит PDF, XML, CSV и MD на этом компьютере.
        Подпапки пропускаются.
      </p>
      <input
        ref={folder}
        hidden
        type="file"
        multiple
        aria-label="Папка за месяц"
        onChange={(e) => choose(e.currentTarget)}
      />
      <input
        ref={select}
        hidden
        type="file"
        multiple
        accept=".pdf,.xml,.csv,.md"
        aria-label="Файлы за месяц"
        onChange={(e) => choose(e.currentTarget)}
      />
      <div className={styles.tools}>
        <Button type="button" variant="primary" onClick={() => folder.current?.click()}>
          Выбрать папку
        </Button>
        <Button type="button" variant="secondary" onClick={() => select.current?.click()}>
          Выбрать файлы
        </Button>
        <Button type="button" variant="secondary" disabled={busy} onClick={() => void read(files)}>
          {files.length ? "Проверить заново" : "Сверить уже загруженное"}
        </Button>
        {files.length > 0 && (
          <Button
            variant="secondary"
            type="button"
            onClick={() => {
              set(null);
              void read([]);
            }}
          >
            Снять выбор
          </Button>
        )}
      </div>
      {busy && <p role="status">Сверяем источники с отчётом…</p>}
      {notice && !busy && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
      {data && <Detail data={data} files={files} />}
    </details>
  );
}
