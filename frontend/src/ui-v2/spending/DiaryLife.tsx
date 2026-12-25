import { useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import type { DiaryLine, FullAnalysis } from "../../api/diaryAnalysis";
import { Button, Select, Table, Td } from "../../components/ui";
import { formatMoney, formatMonthKey } from "../../lib/format";
import { sumMoneyAmounts } from "../../lib/money";
import sheet from "../ReportSheet.module.css";
import { analysisSources as sources, Section, shortDate, spendingPath, typeLabels } from "./common";
import { DiaryCadenceDialog, ReviewProgress } from "./DiaryCadenceDialog";
import { DiaryEditDialog, type EditTarget } from "./DiaryEditDialog";
import styles from "./DiaryLife.module.css";

const buckets = {
  known: "Все расходы",
  ordinary: "Обычные",
  events: "События",
  one_off: "Разовые",
  unknown: "Не разобрано",
  subscriptions: "Подписки",
  queue: "Крупные и неразобранные",
};
type Filter = keyof typeof buckets;
const reasons = {
  schedule: "По графику",
  report: "По отчёту",
  owner: "Личный выбор",
  mortgage: "Ипотека",
  refund: "По исходной покупке",
  lost_link: "Покупка не найдена. Проверь связь с возвратом.",
  refund_excess: "Сумма возвратов больше стоимости покупки. Проверь связи.",
  refund_date: "Покупка позже возврата. Проверь связи.",
  refund_unverified: "Проверь статус покупки и возвратов.",
  unclassified: "Без пометки",
};
const labels = {
  regular: "Регулярная",
  one_off: "Разовая",
  subscription: "Подписка",
  unknown: "Не разобрана",
};

function PurchaseLink({ purchase }: { purchase: string }) {
  const location = useLocation();
  const [month, ref] = purchase.split(":");
  const sameMonth = new URLSearchParams(location.search).get("month") === month;
  return (
    <Link
      to={sameMonth ? location : `${spendingPath}/analysis?month=${month}`}
      state={{ diaryPurchase: { month, ref } }}
    >
      Покупка № {ref.slice(1)} · {formatMonthKey(month)}
    </Link>
  );
}

function Line({
  row,
  edit,
  queue,
}: {
  row: DiaryLine;
  edit: (row: DiaryLine) => void;
  queue: boolean;
}) {
  return (
    <tr>
      <Td>
        {shortDate(row.date)}
        <small>
          {sources[row.source]} · № {row.ref.slice(1)}
        </small>
      </Td>
      <Td>
        {row.category}
        {queue && row.description && row.description !== row.category && (
          <small>{row.description}</small>
        )}
        <small>
          {typeLabels[row.expense_type]}
          {row.group !== "Без группы" && ` · ${row.group}`}
        </small>
        {row.payment && (
          <small>
            {row.payment.automatic ? "По получателю" : "Связь подтверждена"} ·{" "}
            {row.payment.category} · {formatMoney(row.payment.report)}
            <br />
            Списаний {row.payment.count} на {formatMoney(row.payment.paid)} · разница{" "}
            {formatMoney(row.payment.difference)}
          </small>
        )}
      </Td>
      <Td>
        {labels[row.cadence]}
        <small>{row.recurring_hint ? "Есть похожие платежи" : reasons[row.reason]}</small>
        {queue && row.edit.refund_of && (
          <small>
            <PurchaseLink purchase={row.edit.refund_of} />
          </small>
        )}
        {row.payment &&
          (row.payment.count > 1 || row.payment.automatic || row.edit.payment_part !== null) && (
            <small>
              {row.edit.payment_part === true
                ? "Часть платежа"
                : row.edit.payment_part === false
                  ? "Самостоятельная покупка"
                  : "Проверь назначение"}
            </small>
          )}
      </Td>
      <Td>{row.event || "—"}</Td>
      <Td numeric>
        {formatMoney(row.amount)}
        {queue && row.bucket === "unknown" && row.amount !== row.impact && (
          <small>Влияние {formatMoney(row.impact)}</small>
        )}
        {row.usual ? (
          <small>Обычно {formatMoney(row.usual)}</small>
        ) : (
          row.large && <small>Крупная покупка</small>
        )}
        {row.pending && <small>В обработке</small>}
      </Td>
      <Td>
        <Button
          id={`analysis-line-${row.ref}`}
          type="button"
          variant="ghost"
          onClick={() => edit(row)}
          aria-label={`Разобрать операцию ${row.ref.slice(1)}`}
        >
          Изменить
        </Button>
      </Td>
    </tr>
  );
}

export function DiaryLife({ data, previous }: { data: FullAnalysis; previous: string | null }) {
  const { editor, life } = data;
  const [filter, choose] = useState<Filter>("known");
  const [group, setGroup] = useState("");
  const [event, setEvent] = useState("");
  const [search, setSearch] = useState("");
  const [order, setOrder] = useState("impact");
  const [limit, setLimit] = useState(25);
  const [editorState, open] = useState<{
    target: EditTarget | DiaryLine[];
    initial: FullAnalysis;
  } | null>(null);
  const [status, setStatus] = useState("");
  const trigger = useRef<HTMLElement | null>(null);
  const hasSubscriptions = editor.rows.some((r) => r.cadence === "subscription");
  const hasRefunds = editor.rows.some((r) => r.amount.startsWith("-"));
  const partial = life.unclassified_count > 0 || data.limits.length > 0;
  const rowsByRef = new Map(editor.rows.map((r) => [r.ref, r]));
  const queue = order === "impact" ? editor.impact_queue : editor.queue;
  const rows = filter === "queue" ? queue.flatMap((ref) => rowsByRef.get(ref) ?? []) : editor.rows;
  const selected = rows.filter(
    (r) =>
      (filter === "known" ||
        filter === "queue" ||
        filter === r.bucket ||
        (filter === "subscriptions" && r.cadence === "subscription")) &&
      (!group || group === r.group) &&
      (!event || event === r.event),
  );
  const candidates = filter === "queue" ? selected.filter((r) => r.selectable) : [];
  const purchase = useLocation().state?.diaryPurchase;
  const purchaseIndex =
    purchase?.month === data.month ? editor.rows.findIndex((r) => r.ref === purchase.ref) : -1;
  useLayoutEffect(() => {
    if (purchaseIndex < 0) return;
    choose("known");
    setGroup("");
    setEvent("");
    setLimit(Math.max(25, purchaseIndex + 1));
    const frame = requestAnimationFrame(() => {
      const button = document.getElementById(`analysis-line-${purchase.ref}`);
      button?.scrollIntoView({ block: "center" });
      button?.focus({ preventScroll: true });
    });
    return () => cancelAnimationFrame(frame);
  }, [purchase, purchaseIndex]);
  function edit(target: EditTarget | DiaryLine[]) {
    setStatus("");
    trigger.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    open({ target, initial: data });
  }
  function reset() {
    choose("known");
    setEvent("");
    setGroup("");
    setLimit(25);
  }
  function pick(key: Filter) {
    reset();
    choose(key);
    if (key === "queue") setLimit(8);
    document.getElementById("analysis-lines")?.scrollIntoView({ block: "start" });
  }
  function closeEdit(saved: boolean) {
    open(null);
    const origin = trigger.current;
    requestAnimationFrame(() => {
      if (origin?.isConnected) origin.focus();
      else
        document
          .querySelector<HTMLElement>("#analysis-lines tbody button, #analysis-lines select")
          ?.focus();
    });
    if (saved) {
      setStatus("Изменения сохранены");
      if (filter !== "queue") reset();
    }
  }
  return (
    <>
      <Section title="Обычные расходы" eyebrow={formatMonthKey(data.month)}>
        <div className={styles.totals}>
          {(["known", "ordinary", "events", "one_off", "unknown"] as const).map((key) => (
            <button
              type="button"
              className={styles.total}
              key={key}
              aria-pressed={filter === key}
              onClick={() => pick(key)}
            >
              <strong className={key === "known" ? sheet.hero : sheet.figureValue}>
                {formatMoney(life[key])}
              </strong>
              <span>
                {buckets[key]}
                {key === "ordinary" && partial && " · известная часть"}
              </span>
            </button>
          ))}
        </div>
        {editor.rows.length ? (
          <div className={styles.filters}>
            <ReviewProgress value={editor.coverage} />
            {editor.queue.length > 0 && (
              <Button variant="secondary" type="button" onClick={() => pick("queue")}>
                Крупные и неразобранные · {editor.queue.length}
              </Button>
            )}
            {editor.labels.length > 0 && <a href="#diary-export-labels">Названия в выгрузке</a>}
          </div>
        ) : (
          <p className={sheet.muted}>За месяц нет учтённых расходов.</p>
        )}
        <div className={styles.filters}>
          <span className={sheet.muted}>
            В обычные входят регулярные расходы вне событий.{" "}
            {editor.rows.length > 0 &&
              (hasRefunds
                ? "Для доли берём покупки за вычетом связанных возвратов того же месяца. Остальные возвраты считаем по модулю. В расходах каждый возврат идёт в минус в месяце получения."
                : "Доля рассчитана по сумме учтённых покупок месяца.")}
          </span>
          {hasSubscriptions && (
            <Button variant="ghost" type="button" onClick={() => pick("subscriptions")}>
              Подписки · {formatMoney(life.subscriptions)}
            </Button>
          )}
        </div>
        {life.ordinary_comparable ? (
          <p>
            Обычные за {formatMonthKey(data.comparison.previous)} ·{" "}
            {formatMoney(life.previous_ordinary)}
          </p>
        ) : (
          data.comparison.comparable && (
            <p className={styles.note}>
              Для сравнения обычных расходов осталось разобрать траты в одном или обоих месяцах.
            </p>
          )
        )}
        {data.limits.length > 0 && (
          <p className={styles.note}>
            Показана известная часть расходов. <a href="#source-check">Проверить охват</a>
          </p>
        )}
        {life.event_totals.length > 0 && (
          <div className={styles.filters}>
            {life.event_totals.map((r) => (
              <Button
                key={r.name}
                variant="secondary"
                type="button"
                onClick={() => {
                  pick("events");
                  setEvent(r.name);
                }}
              >
                {r.name} · {formatMoney(r.amount)}
              </Button>
            ))}
          </div>
        )}
        {editor.mortgage_review.length > 0 && (
          <details className={styles.disclosure}>
            <summary>
              Сверить тип ипотечных платежей · {editor.mortgage_review.length} за всю историю
            </summary>
            <p>
              Плановые платежи обычно обязательные. Принятый отчёт сохранится. Если снова примешь
              дневник в черновике, Finance учтёт выбранный тип ипотечного платежа.
            </p>
            <Table className={styles.table}>
              <thead>
                <tr>
                  <th>Месяц</th>
                  <th>Дневник</th>
                  <th>Отчёт</th>
                  <th>В разборе</th>
                  <th className="num">Платёж</th>
                </tr>
              </thead>
              <tbody>
                {editor.mortgage_review.map((r) => (
                  <tr key={r.month + r.ref}>
                    <Td>
                      {r.month === data.month ? (
                        <Button
                          type="button"
                          variant="ghost"
                          onClick={() => {
                            const entry = rowsByRef.get(r.ref);
                            if (entry) edit(entry);
                          }}
                        >
                          Изменить № {r.ref.slice(1)}
                        </Button>
                      ) : (
                        <Link to={`${spendingPath}/analysis?month=${r.month}`}>
                          {formatMonthKey(r.month)} · № {r.ref.slice(1)}
                        </Link>
                      )}
                    </Td>
                    <Td>{typeLabels[r.source_type]}</Td>
                    <Td>{r.report_type ? typeLabels[r.report_type] : "—"}</Td>
                    <Td>{typeLabels[r.expense_type]}</Td>
                    <Td numeric>{formatMoney(r.amount)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </details>
        )}
      </Section>
      <Section
        title="Крупные покупки"
        actions={
          <Button variant="secondary" type="button" onClick={() => edit("threshold")}>
            От {formatMoney(life.threshold)} · изменить порог
          </Button>
        }
      >
        {life.large.length > 0 ? (
          <Table className={styles.table}>
            <thead>
              <tr>
                <th>Дата и источник</th>
                <th>Категория и группа</th>
                <th>Покупка</th>
                <th className="num">Сумма</th>
                <th>Возвраты</th>
                <th className="num">Стоимость</th>
              </tr>
            </thead>
            <tbody>
              {life.large.map((row) => (
                <tr key={row.ref}>
                  <Td>
                    {shortDate(row.date)}
                    <small>{sources[row.source]}</small>
                  </Td>
                  <Td>
                    {row.category}
                    <small>{row.group}</small>
                  </Td>
                  <Td>
                    <Button
                      variant="ghost"
                      type="button"
                      onClick={() => {
                        const entry = editor.rows.find((r) => r.ref === row.ref);
                        if (entry) edit(entry);
                      }}
                    >
                      {row.description} · № {row.ref.slice(1)}
                    </Button>
                  </Td>
                  <Td numeric>{formatMoney(row.amount)}</Td>
                  <Td>
                    {row.refunds.length
                      ? row.refunds.map((r) => (
                          <div key={`${r.month}-${r.ref}`}>
                            {formatMoney(r.amount)}
                            <small>
                              {formatMonthKey(r.month)} · № {r.ref.slice(1)}
                            </small>
                          </div>
                        ))
                      : "—"}
                  </Td>
                  <Td numeric>{formatMoney(row.net)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        ) : (
          <p className={sheet.muted}>Покупок на эту сумму нет.</p>
        )}
      </Section>
      {editor.rows.length > 0 && (
        <Section
          id="analysis-lines"
          title="Состав расходов"
          actions={
            <Button type="button" variant="ghost" onClick={reset}>
              Все операции · {editor.rows.length}
            </Button>
          }
        >
          <p className={sheet.muted}>
            Категория и пометки меняют разбор и выгрузку дневника. Суммы и записи отчёта остаются
            прежними, даже за закрытые месяцы.
          </p>
          {filter === "queue" && (
            <div className={styles.filters}>
              <Select
                aria-label="Сортировка очереди"
                value={order}
                onChange={(e) => setOrder(e.target.value)}
              >
                <option value="impact">По влиянию на остаток</option>
                <option value="priority">По приоритету</option>
              </Select>
              {candidates.length > 0 && (
                <Button variant="primary" onClick={() => edit(candidates)}>
                  Разметить несколько
                </Button>
              )}
              <span className={sheet.muted}>
                В очереди также покупки от {formatMoney(life.threshold)} и заметные отклонения от
                обычной суммы.
              </span>
            </div>
          )}
          <div className={styles.filters}>
            <Select
              aria-label="Какие расходы показать"
              value={filter}
              onChange={(e) => {
                choose(e.target.value as Filter);
                setLimit(e.target.value === "queue" ? 8 : 25);
              }}
            >
              {Object.entries(buckets).map(([key, title]) => (
                <option key={key} value={key}>
                  {title}
                </option>
              ))}
            </Select>
            <Select
              aria-label="Аналитическая группа"
              value={group}
              onChange={(e) => {
                setGroup(e.target.value);
                setLimit(25);
              }}
            >
              <option value="">Все группы</option>
              {life.groups.map((r) => (
                <option key={r.name} value={r.name}>
                  {r.name} · {formatMoney(r.amount)}
                </option>
              ))}
            </Select>
            {life.event_totals.length > 0 && (
              <Select
                aria-label="Событие"
                value={event}
                onChange={(e) => {
                  setEvent(e.target.value);
                  setLimit(25);
                }}
              >
                <option value="">Любое событие</option>
                {life.event_totals.map((r) => (
                  <option key={r.name} value={r.name}>
                    {r.name}
                  </option>
                ))}
              </Select>
            )}
            <span className={sheet.muted}>
              В выборке · {selected.length}
              {selected.length > 0 &&
                ` на ${formatMoney(sumMoneyAmounts(selected.map((r) => r.amount)))}`}
            </span>
          </div>
          {status && <p role="status">{status}</p>}
          {selected.length ? (
            <Table className={styles.table}>
              <thead>
                <tr>
                  <th>Дата и источник</th>
                  <th>Категория и тип</th>
                  <th>Регулярность</th>
                  <th>Событие</th>
                  <th className="num">Сумма</th>
                  <th aria-label="Действия" />
                </tr>
              </thead>
              <tbody>
                {selected.slice(0, limit).map((row) => (
                  <Line key={row.ref} row={row} edit={edit} queue={filter === "queue"} />
                ))}
              </tbody>
            </Table>
          ) : (
            <p className={sheet.muted}>Таких операций в выборке нет.</p>
          )}
          {selected.length > limit && (
            <Button variant="secondary" onClick={() => setLimit(limit + 25)}>
              Показать ещё
            </Button>
          )}
        </Section>
      )}
      {editor.labels.length > 0 && (
        <Section title="Названия в выгрузке" id="diary-export-labels">
          <p className={sheet.muted}>
            Для всех месяцев. У неизвестных категорий останется номер в пределах файла. Можно
            выбрать нейтральное название из списка или отменить выбор.
          </p>
          <details className={styles.disclosure}>
            <summary>Проверить названия · {editor.labels.length}</summary>
            <input
              type="search"
              placeholder="Найти категорию"
              aria-label="Найти категорию"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <Table className={styles.table}>
              <thead>
                <tr>
                  <th>В разборе</th>
                  <th>В выгрузке</th>
                  <th>Выбор</th>
                </tr>
              </thead>
              <tbody>
                {editor.labels
                  .filter((item) =>
                    [item.category, item.label].some((name) =>
                      name.toLowerCase().includes(search.trim().toLowerCase()),
                    ),
                  )
                  .map((entry) => (
                    <tr key={entry.ref}>
                      <Td>{entry.category}</Td>
                      <Td>{entry.label}</Td>
                      <Td>
                        <Button type="button" variant="ghost" onClick={() => edit(entry)}>
                          {entry.choice ? "Изменить выбор" : "Выбрать название"}
                        </Button>
                      </Td>
                    </tr>
                  ))}
              </tbody>
            </Table>
          </details>
        </Section>
      )}
      {editorState &&
        (Array.isArray(editorState.target) ? (
          <DiaryCadenceDialog
            initial={editorState.initial}
            rows={editorState.target}
            currentRevision={editor.revision}
            previous={previous}
            onClose={closeEdit}
          />
        ) : (
          <DiaryEditDialog
            initial={editorState.initial}
            target={editorState.target}
            previous={previous}
            onClose={closeEdit}
          />
        ))}
    </>
  );
}
