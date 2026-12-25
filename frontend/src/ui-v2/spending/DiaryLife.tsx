import { useLayoutEffect, useRef, useState, useEffect, useMemo } from "react";
import { Link, useLocation, useSearchParams, useNavigate } from "react-router";
import type { DiaryLine, FullAnalysis } from "../../api/diaryAnalysis";
import { Button, Input, Select, Table, Td } from "../../components/ui";
import { formatMoney, formatMonthKey } from "../../lib/format";
import { sumMoneyAmounts } from "../../lib/money";
import sheet from "../ReportSheet.module.css";
import { analysisSources as sources, Section, shortDate, spendingPath, typeLabels } from "./common";
import {
  type CadenceReceipt,
  DiaryCadenceDialog,
  ReviewProgress,
  UndoCadenceDialog,
} from "./DiaryCadenceDialog";
import { DiaryEditDialog, type EditTarget } from "./DiaryEditDialog";
import styles from "./DiaryLife.module.css";
import { useDiaryContext } from "./ExpenseTabs";
import { types } from "./common";
import { Segmented } from "../SelectionIndicator";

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
  chosen,
  toggle,
}: {
  row: DiaryLine;
  edit: (row: DiaryLine) => void;
  queue: boolean;
  chosen: boolean;
  toggle: () => void;
}) {
  return (
    <tr data-selected={chosen}>
      <Td>
        {row.selectable && (
          <input
            aria-label={`Отметить покупку ${row.ref.slice(1)}`}
            type="checkbox"
            checked={chosen}
            onChange={toggle}
          />
        )}
      </Td>
      <Td>
        {shortDate(row.date)}
        <small>
          {sources[row.source]} · № {row.ref.slice(1)}
        </small>
      </Td>
      <Td>
        {row.category}
        {row.description && row.description !== row.category && <small>{row.description}</small>}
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
        {row.edit.refund_of && (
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

export function DiaryLife({
  data,
  previous,
  sourceCategory,
}: {
  data: FullAnalysis;
  previous: string | null;
  sourceCategory?: string;
}) {
  const [params] = useSearchParams();
  const location = useLocation();
  const context = useDiaryContext(data.month);
  const saved = location.state?.filters;
  const preset = params.get("bucket");
  const start = preset && Object.hasOwn(buckets, preset) ? (preset as Filter) : "known";
  const [category, setCategory] = useState<string>(saved?.category ?? "");
  const [base, setBase] = useState<string>(saved?.base ?? sourceCategory ?? "");
  const [type, setType] = useState<string>(
    saved?.type ?? types.find((type) => type === params.get("type")) ?? "",
  );
  const [needle, setNeedle] = useState<string>(saved?.needle ?? "");
  const [receipt, setReceipt] = useState<CadenceReceipt>();
  const [undo, setUndo] = useState(false);
  const [selection, setSelection] = useState<{ revision: string; refs: string[] }>();
  const { editor, life } = data;
  const [filter, choose] = useState<Filter>(saved?.filter ?? start);
  const [group, setGroup] = useState<string>(saved?.group ?? "");
  const [event, setEvent] = useState<string>(saved?.event ?? "");
  const [more, setMore] = useState(Boolean(group || event));
  const [search, setSearch] = useState("");
  const [order, setOrder] = useState("impact");
  const [limit, setLimit] = useState(25);
  const [editorState, open] = useState<{
    target: EditTarget | DiaryLine[];
    initial: FullAnalysis;
  } | null>(null);
  const [status, setStatus] = useState("");
  const trigger = useRef<HTMLElement | null>(null);
  const hasRefunds = editor.rows.some((r) => r.amount.startsWith("-"));
  const partial = life.unclassified_count > 0 || data.limits.length > 0;
  const rowsByRef = new Map(editor.rows.map((r) => [r.ref, r]));
  const queue = order === "impact" ? editor.impact_queue : editor.queue;
  const rows = filter === "queue" ? queue.flatMap((ref) => rowsByRef.get(ref) ?? []) : editor.rows;
  const find = needle.trim().toLocaleLowerCase("ru");
  const selected = rows.filter(
    (r) =>
      (filter === "known" ||
        filter === "queue" ||
        filter === r.bucket ||
        (filter === "subscriptions" && r.cadence === "subscription")) &&
      (!category || category === r.category) &&
      (!base || base === r.base_category) &&
      (!type || type === r.source_type) &&
      (!find ||
        [r.description, r.category, r.original, r.group, r.event].some((text) =>
          text?.toLocaleLowerCase("ru").includes(find),
        )) &&
      (!group || group === r.group) &&
      (!event || event === r.event),
  );
  const candidates = selected.filter((r) => r.selectable);
  const chosen = candidates.filter(
    (row) => selection?.revision === editor.revision && selection.refs.includes(row.ref),
  );
  const filters = useMemo(
    () => ({ filter, category, base, needle, group, event, type }),
    [filter, category, base, needle, group, event, type],
  );
  const navigate = useNavigate();
  // Keep private search text in this history entry only. Import and Back restore the same slice.
  const narrowed = Boolean(category || base || needle || group || event || type);
  const initial = useRef(filters);
  useEffect(() => {
    if (initial.current === filters) return;
    initial.current = filters;
    if (location.state?.diaryPurchase && filters.filter === "known" && !narrowed) return;
    const { diaryPurchase: _purchase, ...state } = location.state ?? {};
    void navigate(location, {
      replace: true,
      preventScrollReset: true,
      state: { ...state, filters },
    });
  }, [filters, navigate, location, narrowed]);
  const amountFilters = [
    "unknown",
    "ordinary",
    "events",
    "one_off",
    "subscriptions",
    "known",
  ] as const;
  function toggle(ref: string) {
    const refs = chosen.map((row) => row.ref);
    setSelection({
      revision: editor.revision,
      refs: refs.includes(ref) ? refs.filter((id) => id !== ref) : [...refs, ref],
    });
  }
  const purchase = useLocation().state?.diaryPurchase;
  const purchaseIndex =
    purchase?.month === data.month ? editor.rows.findIndex((r) => r.ref === purchase.ref) : -1;
  useLayoutEffect(() => {
    if (purchaseIndex < 0) return;
    choose("known");
    setGroup("");
    setEvent("");
    setBase("");
    setType("");
    setCategory("");
    setNeedle("");
    setSelection(undefined);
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
    setBase("");
    setType("");
    setCategory("");
    setNeedle("");
    setSelection(undefined);
    setLimit(25);
  }
  function pick(key: Filter) {
    choose(key);
    setSelection(undefined);
    setLimit(key === "queue" ? 8 : 25);
  }
  function closeEdit(saved: boolean, next?: CadenceReceipt) {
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
      setReceipt(next);
      setSelection(undefined);
    }
  }
  return (
    <>
      {editor.rows.length ? (
        <section
          id="analysis-lines"
          className={`${sheet.section} ${styles.review}`}
          aria-label="Операции"
        >
          <ReviewProgress value={editor.coverage} />
          <Segmented className={styles.buckets} aria-label="Фильтр регулярности">
            {amountFilters.map((key) => (
              <Button key={key} aria-pressed={filter === key} onClick={() => pick(key)}>
                <span>
                  {buckets[key]}
                  {key === "ordinary" && partial && " · известная часть"}
                </span>
                <strong>
                  {key === "known" && life.known === editor.coverage.total
                    ? `${editor.rows.length} оп.`
                    : formatMoney(life[key])}
                </strong>
              </Button>
            ))}
          </Segmented>
          <div className={styles.filters}>
            <Select
              aria-label="Категория разбора"
              value={base ? "base" : category ? `category:${category}` : ""}
              onChange={(e) => {
                setBase("");
                setCategory(e.target.value.slice(9));
                setLimit(25);
                setSelection(undefined);
              }}
            >
              <option value="">Все категории</option>
              {base && <option value="base">В дневнике · {base}</option>}
              {Array.from(new Set(editor.rows.map((row) => row.category)))
                .sort()
                .map((name) => (
                  <option value={`category:${name}`} key={name}>
                    {name}
                  </option>
                ))}
            </Select>
            {type && (
              <Button
                variant="ghost"
                onClick={() => {
                  setType("");
                  setSelection(undefined);
                }}
              >
                {typeLabels[type as keyof typeof typeLabels]} ×
              </Button>
            )}
            <Input
              aria-label="Поиск операций"
              type="search"
              placeholder="Найти покупку"
              value={needle}
              onChange={(e) => {
                setNeedle(e.target.value);
                setSelection(undefined);
                setLimit(25);
              }}
            />

            <Button variant="ghost" aria-expanded={more} onClick={() => setMore(!more)}>
              Ещё фильтры{group || event ? " •" : ""}
            </Button>
            {narrowed && (
              <Button type="button" variant="ghost" onClick={reset}>
                Все операции · {editor.rows.length}
              </Button>
            )}
            {editor.queue.length > 0 && (
              <Button
                variant="secondary"
                type="button"
                aria-pressed={filter === "queue"}
                onClick={() => pick(filter === "queue" ? "known" : "queue")}
              >
                Крупные и неразобранные · {editor.queue.length}
              </Button>
            )}
            <Link
              to={`/v2/data/rules?month=${data.month}`}
              state={{ diary: { ...context.diary, filters } }}
            >
              Категории и правила →
            </Link>
          </div>
          {more && (
            <div className={styles.filters}>
              <Select
                aria-label="Аналитическая группа"
                value={group}
                onChange={(e) => {
                  setGroup(e.target.value);
                  setSelection(undefined);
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
                    setSelection(undefined);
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
            </div>
          )}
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
              <span className={sheet.muted}>
                В очереди также покупки от {formatMoney(life.threshold)} и заметные отклонения от
                обычной суммы.
              </span>
            </div>
          )}

          <div className={styles.filters}>
            <span className={sheet.muted}>
              В выборке · {selected.length}
              {selected.length > 0 &&
                (narrowed || filter === "queue") &&
                ` на ${formatMoney(sumMoneyAmounts(selected.map((r) => r.amount)))}`}
            </span>
            {!!candidates.length && (
              <Button variant="primary" onClick={() => edit(candidates)}>
                {chosen.length
                  ? `Разметить выбранные · ${chosen.length} на ${formatMoney(sumMoneyAmounts(chosen.map((r) => r.amount)))}`
                  : "Разметить несколько"}
              </Button>
            )}
            {status && <p role="status">{status}</p>}
            {receipt?.revision === editor.revision && (
              <Button variant="secondary" onClick={() => setUndo(true)}>
                Отменить последнюю разметку
              </Button>
            )}
          </div>
          {selected.length ? (
            <Table className={styles.table}>
              <thead>
                <tr>
                  <th aria-label="Выбор" />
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
                  <Line
                    key={row.ref}
                    row={row}
                    edit={edit}
                    queue={filter === "queue"}
                    chosen={chosen.includes(row)}
                    toggle={() => toggle(row.ref)}
                  />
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
        </section>
      ) : (
        <p className={sheet.muted}>За месяц нет учтённых расходов.</p>
      )}
      <div className={`${sheet.section} ${styles.review}`}>
        <details className={styles.disclosure}>
          <summary>Как считается доля и что входит в обычные расходы</summary>
          <div className={styles.filters}>
            <span className={sheet.muted}>
              В обычные входят регулярные расходы вне событий.{" "}
              {editor.rows.length > 0 &&
                (hasRefunds
                  ? "Для доли берём покупки за вычетом связанных возвратов того же месяца. Остальные возвраты считаем по модулю. В расходах каждый возврат идёт в минус в месяце получения."
                  : "Доля рассчитана по сумме учтённых покупок месяца.")}
            </span>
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
              Показана известная часть расходов.{" "}
              <Link to={{ hash: "#source-check", search: location.search }}>Проверить охват</Link>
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

          <p className={sheet.muted}>
            Категория и пометки меняют разбор и выгрузку дневника. Суммы и записи отчёта остаются
            прежними, даже за закрытые месяцы.
          </p>
        </details>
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

        <details className={styles.disclosure}>
          <summary>Крупные покупки и порог · {formatMoney(life.threshold)}</summary>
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
        </details>
        {editor.labels.length > 0 && (
          <details id="diary-export-labels" className={styles.disclosure}>
            <summary>Проверить названия в выгрузке · {editor.labels.length}</summary>
            <p className={sheet.muted}>
              Для всех месяцев. У неизвестных категорий останется номер в пределах файла. Можно
              выбрать нейтральное название из списка или отменить выбор.
            </p>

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
        )}
      </div>
      {undo && receipt && (
        <UndoCadenceDialog
          data={data}
          previous={previous}
          receipt={receipt}
          onClose={(message) => {
            setUndo(false);
            if (message) {
              setReceipt(undefined);
              setStatus(message);
              setSelection(undefined);
            }
          }}
        />
      )}
      {editorState &&
        (Array.isArray(editorState.target) ? (
          <DiaryCadenceDialog
            initial={editorState.initial}
            rows={editorState.target}
            initialSelection={chosen.map((row) => row.ref)}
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
