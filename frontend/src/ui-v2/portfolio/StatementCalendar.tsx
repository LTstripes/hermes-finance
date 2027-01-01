import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { apiRequest } from "../../api/client";
import { displayMetric, periodLabel, unavailable } from "../returns/model";
import { type DailyTwrr, dailyGap } from "../returns/PortfolioRates";
import { useReturnsInvalidated } from "../returns/useReturnsInvalidated";
import { Segmented } from "../SelectionIndicator";
import { UiV2WidgetState } from "../UiV2StateBlocks";
import styles from "./StatementCalendar.module.css";
import { StatementReview } from "./StatementReview";

type Row = {
  start: string;
  end: string;
  kind: "year" | "month" | "quarter";
  estimate: DailyTwrr;
  exact_twrr?: {
    value: string;
    basis: "statement_no_external_flows" | "statement_no_external_flows_xml";
  } | null;
};
type Group = {
  account_ids: number[];
  label: string;
  rows: Row[];
  longest_confirmed?: Pick<Row, "start" | "end" | "exact_twrr"> | null;
};
type Calendar = { end: string; groups: Group[] };
const months = [
  "Январь",
  "Февраль",
  "Март",
  "Апрель",
  "Май",
  "Июнь",
  "Июль",
  "Август",
  "Сентябрь",
  "Октябрь",
  "Ноябрь",
  "Декабрь",
];
function label(row: Row) {
  const i = Number(row.end.slice(5, 7)) - 1;
  if (row.kind === "year") return i === 11 ? "За год" : "С начала года";
  if (row.kind === "month") return months[i];
  const start = i - (i % 3);
  const q = ["I", "II", "III", "IV"][Math.floor(i / 3)];
  return i % 3 === 2
    ? `${q} квартал`
    : start === i
      ? months[i]
      : `${months[start]} – ${months[i].toLowerCase()}`;
}
function money(value?: string | null, signed = false) {
  return displayMetric({ ...unavailable, value: value ?? null, unit: "kopecks" }, signed);
}
function pct(value?: string | null) {
  return displayMetric({ ...unavailable, value: value ?? null, unit: "fraction" });
}

function usesXml(row: Row) {
  return row.exact_twrr?.basis === "statement_no_external_flows_xml";
}

function QuoteButton({ end }: { end: string }) {
  const cache = useQueryClient();
  const update = useMutation({
    mutationFn: () =>
      apiRequest<{ added: number; existing: number; missing: number }>(
        "/api/returns/statement-periods/quotes",
        { method: "POST", body: { end } },
      ),
    onSuccess: async () => {
      await cache.invalidateQueries({ queryKey: ["returns"] });
    },
  });
  return (
    <div className={styles.action}>
      <button type="button" disabled={update.isPending} onClick={() => update.mutate()}>
        {update.isPending ? "Получаем цены…" : "Загрузить цены из Т‑Инвестиций"}
      </button>
      <small aria-live="polite">
        {update.isError
          ? "Проверь подключение Т‑Инвестиций и доступ к локальному файлу цен."
          : update.data
            ? `Загружено ${update.data.added} · уже было ${update.data.existing} · осталось ${update.data.missing}`
            : "Запрашиваем только недостающие цены. Суммы и номера счетов остаются на компьютере."}
      </small>
    </div>
  );
}

export function StatementCalendar({ end, back }: { end: string; back: string }) {
  const key = ["returns", "statement-periods", end];
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) =>
      apiRequest<Calendar>(`/api/returns/statement-periods?end=${end}`, { signal }),
    retry: false,
  });
  const stale = useReturnsInvalidated(key);
  const [scope, setScope] = useState("");
  const [params] = useSearchParams();
  const [detail, setDetail] = useState<"quarter" | "month">(
    params.get("statement_detail") === "month" ? "month" : "quarter",
  );
  // Keep only the selection controls mounted while the figures are retired.
  // A lost write response invalidates the calendar before the mutation settles.
  const calendar = query.data?.end === end ? query.data : null;
  const data = !stale && !query.isError ? calendar : null;
  const id = (g: Group) => g.account_ids.join("/");
  const selection = calendar?.groups.find((g) => scope === id(g)) ?? calendar?.groups[0];
  const selected = data ? selection : undefined;
  const year = selected?.rows.find((r) => r.kind === "year");
  const rows = selected?.rows.filter((r) => r.kind === detail) ?? [];
  const showExact = selected?.rows.some((r) => r.exact_twrr != null);
  const summary = year?.estimate.pnl_kopecks != null ? year.estimate : null;
  const gap = selected?.rows.find((r) => r.estimate.status === "unavailable")?.estimate;
  const missing = data?.groups.some((g) =>
    g.rows.some((r) => r.estimate.reason === "missing_price"),
  );
  return (
    <section className={styles.wrap} aria-label="Брокерские счета по выпискам">
      <header className={styles.header}>
        <div>
          <Link to={back}>← Доходность портфеля</Link>
          <h2>
            {data?.groups.length === 1 ? selected?.label : "Брокерские счета"} · {end.slice(0, 4)}
          </h2>
          {year && <small>{periodLabel(year)} · с учётом денег, бумаг и выплат</small>}
        </div>
        {data && data.groups.length > 1 && (
          <Segmented aria-label="Счета по выпискам">
            {data.groups.map((g) => (
              <button
                key={id(g)}
                type="button"
                aria-pressed={selected === g}
                onClick={() => setScope(id(g))}
              >
                {g.label}
              </button>
            ))}
          </Segmented>
        )}
      </header>
      {selected && year ? (
        <>
          {summary && (
            <div className={styles.summary}>
              {[
                ["Заработано", money(summary.pnl_kopecks, true)],
                ["Дневная TWRR", pct(summary.value)],
                ["XIRR за период", pct(summary.xirr_period)],
                ["Дитц за период", pct(summary.modified_dietz)],
              ].map(([name, v]) => (
                <div key={name}>
                  <span>{name}</span>
                  <strong>{v}</strong>
                </div>
              ))}
            </div>
          )}
          <div className={styles.header}>
            <strong>Результаты по выпискам</strong>
            <Segmented aria-label="Разбивка доходности">
              <button
                type="button"
                aria-pressed={detail === "quarter"}
                onClick={() => setDetail("quarter")}
              >
                Кварталы
              </button>
              <button
                type="button"
                aria-pressed={detail === "month"}
                onClick={() => setDetail("month")}
              >
                Месяцы
              </button>
            </Segmented>
          </div>
          <div className={styles.grid}>
            <table>
              <thead>
                <tr>
                  <th>Период</th>
                  <th>Свои деньги</th>
                  <th>Подарки</th>
                  <th>Результат</th>
                  <th>Дневная TWRR</th>
                  {showExact && <th>Точная TWRR</th>}
                  <th>XIRR</th>
                  <th>Дитц</th>
                </tr>
              </thead>
              <tbody>
                {[...rows, year].map((row) => {
                  const a = row.estimate;
                  return (
                    <tr
                      key={row.kind + row.end}
                      className={row === year ? styles.total : undefined}
                    >
                      <th scope="row">{label(row)}</th>
                      {a.pnl_kopecks != null ? (
                        <>
                          <td>{money(a.net_funding_kopecks)}</td>
                          <td>{money(a.gifts_kopecks)}</td>
                          <td>{money(a.pnl_kopecks, true)}</td>
                          <td>{pct(a.value)}</td>
                          {showExact && (
                            <td>
                              {pct(row.exact_twrr?.value)}
                              {usesXml(row) && " *"}
                            </td>
                          )}
                          <td>{pct(a.xirr_period)}</td>
                          <td>{pct(a.modified_dietz)}</td>
                        </>
                      ) : (
                        <>
                          <td colSpan={4}>
                            {a.reason === "missing_price"
                              ? "Нужны цены закрытия"
                              : "Период не покрыт полностью"}
                          </td>
                          {showExact && (
                            <td>
                              {pct(row.exact_twrr?.value)}
                              {usesXml(row) && " *"}
                            </td>
                          )}
                          <td>{pct(a.xirr_period)}</td>
                          <td>{pct(a.modified_dietz)}</td>
                        </>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {gap && (
            <p role="status">
              {dailyGap(gap) ??
                "Сверь исходные выписки и состав брокерских счетов за недостающие даты."}
            </p>
          )}
          {missing && <QuoteButton end={end} />}
          {selected.longest_confirmed?.exact_twrr && (
            <small>
              Самый длинный подтверждённый период в этом году ·{" "}
              {periodLabel(selected.longest_confirmed)} · точная TWRR{" "}
              <strong>{pct(selected.longest_confirmed.exact_twrr.value)}</strong>
              {selected.longest_confirmed.exact_twrr.basis === "statement_no_external_flows_xml" &&
                " *"}
            </small>
          )}
          {([...rows, year].some(usesXml) ||
            selected.longest_confirmed?.exact_twrr?.basis ===
              "statement_no_external_flows_xml") && (
            <small>
              * После сверки расхождения с PDF для отмеченного периода выбрана оценка из XML
              брокера.
            </small>
          )}
          <small>
            {showExact && (
              <>
                Точная TWRR рассчитана по оценкам брокера на обеих границах периода без внешних
                движений. Прочерк означает, что подтверждений для этого периода недостаточно.{" "}
              </>
            )}
            Все проценты рассчитаны за указанный период. Дневная TWRR — оценка по ценам закрытия с
            потоками в конце дня. XIRR и модифицированный Дитц учитывают даты и суммы пополнений и
            выводов.
          </small>
          {summary && (
            <details>
              <summary>Как сошёлся результат</summary>
              <p>
                На начало {money(summary.opening_kopecks)} · свои деньги за вычетом выводов{" "}
                {money(summary.net_funding_kopecks)} · подарки {money(summary.gifts_kopecks)} · на
                конец {money(summary.closing_kopecks)}.
              </p>
              <p>
                Собственные взносы и подарки исключены из прибыли. Купоны, дивиденды и комиссии уже
                учтены. Внешних дат движения денег — {summary.flow_dates.length}.
              </p>
              {summary.warnings.includes("assumed_flow") && (
                <p>Часть поступлений определена автоматически по назначению платежа.</p>
              )}
              {summary.warnings.includes("source_control_mismatch") && (
                <p>При разнице итогов PDF и XML взяты остатки по фактической поставке бумаг.</p>
              )}
              {summary.warnings.includes("source_sections_not_financially_accepted") && (
                <p>
                  Расчёт по выпискам доступен до окончательного подтверждения всех разделов в учёте.
                </p>
              )}
            </details>
          )}
        </>
      ) : (
        <UiV2WidgetState
          title={
            query.isFetching
              ? "Сверяем остатки и движения по выпискам…"
              : query.isError
                ? "Не удалось загрузить доходность"
                : stale
                  ? "Нужно обновить результаты по выпискам"
                  : "Нет связанных брокерских счетов за этот период"
          }
          retry={
            query.isError || (stale && !query.isFetching) ? () => void query.refetch() : undefined
          }
        />
      )}
      {selection && (
        <StatementReview
          key={id(selection) + end}
          accounts={selection.account_ids}
          calendarReady={!!selected && !!year}
          periods={selection.rows
            .filter((r) => r.kind === "month")
            .map((r) => ({ start: r.start, end: r.end, label: label(r) }))}
        />
      )}
    </section>
  );
}
