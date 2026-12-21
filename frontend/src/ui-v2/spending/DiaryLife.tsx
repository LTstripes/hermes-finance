import { useState } from "react";
import type { DiaryLine, FullAnalysis } from "../../api/diaryAnalysis";
import { Button, Select, Table, Td } from "../../components/ui";
import { formatMoney, formatMonthKey } from "../../lib/format";
import { sumMoneyAmounts } from "../../lib/money";
import sheet from "../ReportSheet.module.css";
import { Section, shortDate } from "./common";
import { DiaryEditDialog, type EditTarget } from "./DiaryEditDialog";
import styles from "./DiaryLife.module.css";

const buckets = {
  known: "Все расходы",
  ordinary: "Обычные",
  events: "События",
  one_off: "Разовые",
  unknown: "Не разобрано",
  subscriptions: "Подписки",
};
type Filter = keyof typeof buckets;
const sources = {
  alfa_csv: "Альфа",
  sber_pdf: "Сбер",
  manual_md: "Ручной файл",
  expense_entries: "Отчёт",
};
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

function Line({ row, edit }: { row: DiaryLine; edit: (row: DiaryLine) => void }) {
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
        <small>{row.group}</small>
      </Td>
      <Td>
        {labels[row.cadence]}
        <small>{row.recurring_hint ? "Есть похожие платежи" : reasons[row.reason]}</small>
      </Td>
      <Td>{row.event || "—"}</Td>
      <Td numeric>
        {formatMoney(row.amount)}
        {row.pending && <small>В обработке</small>}
      </Td>
      <Td>
        <Button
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
  const [limit, setLimit] = useState(25);
  const [editorState, open] = useState<{ target: EditTarget; initial: FullAnalysis } | null>(null);
  const [status, setStatus] = useState("");
  const hasSubscriptions = editor.rows.some((r) => r.cadence === "subscription");
  const selected = editor.rows.filter(
    (r) =>
      (filter === "known" ||
        filter === r.bucket ||
        (filter === "subscriptions" && r.cadence === "subscription")) &&
      (!group || group === r.group) &&
      (!event || event === r.event),
  );
  function edit(target: EditTarget) {
    setStatus("");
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
    document.getElementById("analysis-lines")?.scrollIntoView({ block: "start" });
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
              <span>{buckets[key]}</span>
            </button>
          ))}
        </div>
        <div className={styles.filters}>
          <span className={sheet.muted}>
            В обычные входят только регулярные расходы вне событий. Возвраты уменьшают расходы в
            месяце получения.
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
                <th>Группа</th>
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
                  <Td>{row.group}</Td>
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
          <div className={styles.filters}>
            <Select
              aria-label="Какие расходы показать"
              value={filter}
              onChange={(e) => {
                choose(e.target.value as Filter);
                setLimit(25);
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
                  <th>Категория и группа</th>
                  <th>Регулярность</th>
                  <th>Событие</th>
                  <th className="num">Сумма</th>
                  <th aria-label="Действия" />
                </tr>
              </thead>
              <tbody>
                {selected.slice(0, limit).map((row) => (
                  <Line key={row.ref} row={row} edit={edit} />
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
      {editorState && (
        <DiaryEditDialog
          {...editorState}
          previous={previous}
          onClose={(saved) => {
            open(null);
            if (saved) {
              setStatus("Изменения сохранены");
              reset();
            }
          }}
        />
      )}
    </>
  );
}
