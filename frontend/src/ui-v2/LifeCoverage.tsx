import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { getLifeCoverage, type CoverageHistory } from "../api/lifeCoverage";
import {
  formatMoney as money,
  formatMonthKey as month,
  formatPercent as percent,
} from "../lib/format";
import sheet from "./ReportSheet.module.css";
import styles from "./UiV2Income.module.css";
import { isQueryReady, UiV2Loading, UiV2WidgetState } from "./UiV2StateBlocks";

const formatPercent = (value: string | null) => percent(value, { digits: 2 });

function whySkipped(reasons: string[]) {
  if (reasons.includes("partial_statement")) return "выписки за часть месяца";
  if (reasons.includes("pending") || reasons.includes("unresolved"))
    return "есть вопросы по операциям";
  return "нет выписок";
}

function Results({ data }: { data: CoverageHistory }) {
  const { totals, months, groups, peak, excluded } = data;
  const partial = groups.length > 0;
  return (
    <div className={sheet.section}>
      {totals ? (
        <>
          <div className={sheet.figures}>
            <div className={sheet.figure}>
              <span className={sheet.figureLabel}>Пассивный доход на руки</span>
              <strong className={sheet.figureValue}>{money(totals.passive)}</strong>
              <span className={sheet.figureDetail}>Учтено месяцев · {months.length} из 12</span>
            </div>
            <div className={sheet.figure}>
              <span className={sheet.figureLabel}>
                {partial ? "Размеченная часть обычной жизни" : "Обычная жизнь"}
              </span>
              <strong className={sheet.figureValue}>{formatPercent(totals.ordinary_pct)}</strong>
              <span className={sheet.figureDetail}>Расходы · {money(totals.ordinary)}</span>
            </div>
            <div className={sheet.figure}>
              <span className={sheet.figureLabel}>Все расходы дневника</span>
              <strong className={sheet.figureValue}>{formatPercent(totals.expenses_pct)}</strong>
              <span className={sheet.figureDetail}>Расходы · {money(totals.expenses)}</span>
            </div>
          </div>
          <div className={sheet.muted}>
            Сравниваем выплаты с тратами за те же месяцы. Обычная жизнь включает регулярные траты и
            подписки за вычетом событий.
            {data.history_start && (
              <> Начало учёта пассивного дохода · {month(data.history_start)}.</>
            )}
            {peak && (
              <>
                {" "}
                Пик выплат · {month(peak.month)} · {formatPercent(peak.share)} дохода за период.
              </>
            )}
            {data.scope_changed && (
              <> Набор счетов или ручных дополнений менялся. Сравнимость месяцев ограничена.</>
            )}
            {(totals.ordinary_pct == null || totals.expenses_pct == null) && (
              <> При нулевых или отрицательных расходах долю не считаем.</>
            )}
          </div>
          {partial && (
            <div>
              <strong>Полная стоимость обычной жизни пока неизвестна.</strong>
              <p className={sheet.muted}>
                Осталось разобрать {money(totals.remaining)} из {money(totals.impact)} (
                {formatPercent(totals.remaining_pct)} по сумме операций без учёта знака).
                {totals.remaining !== totals.unknown && (
                  <> После возвратов · {money(totals.unknown)}.</>
                )}
              </p>
              <div className={styles.periodControls}>
                {groups.map((g) => (
                  <Link
                    key={g.month + g.category}
                    to={`/v2/spending/analysis?month=${g.month}&bucket=unknown`}
                    state={{ filters: { category: g.category } }}
                  >
                    {month(g.month)} · {g.category} · {money(g.amount)} →
                  </Link>
                ))}
              </div>
            </div>
          )}
          <div className={styles.coverageMonths}>
            <table className={styles.planTable} aria-label="Покрытие расходов по месяцам">
              <thead>
                <tr>
                  <th>Месяц</th>
                  <th>Счетов</th>
                  <th>Пассивный доход</th>
                  <th>Обычная жизнь{partial && " по отметкам"}</th>
                  <th>Все расходы</th>
                </tr>
              </thead>
              <tbody>
                {months.map((row) => (
                  <tr key={row.month}>
                    <th scope="row">{month(row.month)}</th>
                    <td>{row.accounts}</td>
                    <td>{money(row.passive)}</td>
                    <td>
                      {money(row.ordinary)} · {formatPercent(row.ordinary_pct)}
                    </td>
                    <td>
                      {money(row.expenses)} · {formatPercent(row.expenses_pct)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <p className={sheet.muted}>
          Пока нет закрытых месяцев с полной выпиской и историей пассивного дохода.
        </p>
      )}
      {excluded.length > 0 && (
        <div className={sheet.muted}>
          Вне расчёта ·{" "}
          {excluded.map((r) => `${month(r.month)} (${whySkipped(r.reasons)})`).join(", ")}
        </div>
      )}
    </div>
  );
}

function ReadCoverage({ monthId }: { monthId: number }) {
  const query = useQuery({
    queryKey: ["spending", "life-coverage", monthId],
    queryFn: ({ signal }) => getLifeCoverage(signal),
    staleTime: 0,
  });
  if (query.isFetching) return <UiV2Loading label="Сопоставляем выплаты и расходы…" />;
  return isQueryReady(query) && query.data?.latest_closed_report_id === monthId ? (
    <Results data={query.data} />
  ) : (
    <UiV2WidgetState
      title="Не удалось сопоставить выплаты и расходы"
      retry={() => void query.refetch()}
    />
  );
}

export function LifeCoverage({ monthId }: { monthId: number }) {
  const [open, setOpen] = useState(false);
  return (
    <details className={styles.analytics} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Какую часть расходов покрыл пассивный доход · обычная жизнь и все расходы</summary>
      {open && <ReadCoverage monthId={monthId} />}
    </details>
  );
}
