import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";

import type { GoalSummary } from "../api/goals";
import { spendingApi, type SpendingMonth } from "../api/spending";
import type { TotalIncomePoint } from "../api/totalIncome";
import type { ReportingMonth } from "../api/types";
import { SidePanel } from "../components/ui/SidePanel";
import { formatMonth } from "../lib/format";
import { toKopecks } from "../lib/money";
import { uiV2GoalsPath } from "./goalRoute";
import { monthPath } from "./spending/common";
import { comparisonFor, comparisonPercent } from "./spendingComparison";
import styles from "./UiV2Home.module.css";
import { isQueryReady, UiV2WidgetState } from "./UiV2StateBlocks";
import { moneyText, moneyWholeText as whole, percentText } from "./valueFormat";

function comparison(data: SpendingMonth) {
  if (!data.loaded) return "Нет записей";
  if (data.partial || !data.total || data.processing_count || data.open_exceptions.count)
    return "Известная часть";
  const sample = comparisonFor(data);
  if (!sample?.months.length)
    return data.comparison ? "Несопоставимые источники" : "Нет полных месяцев для сравнения";
  const delta = comparisonPercent(sample);
  const period = `за ${sample.months.length} мес.`;
  if (delta === null) return `Нет базы для % к среднему ${period}`;
  if (/^-?0(?:\.0+)?$/.test(delta)) return `На уровне среднего ${period}`;
  return `На ${percentText(delta.replace(/^-/, ""), 1)} ${delta.startsWith("-") ? "ниже" : "выше"} среднего ${period}`;
}

type MonthFactsProps = {
  month: ReportingMonth;
  point?: TotalIncomePoint;
  loadingIncome: boolean;
};

function MonthFacts({ month, point, loadingIncome }: MonthFactsProps) {
  const key = `${month.year}-${String(month.month).padStart(2, "0")}`;
  const query = useQuery({
    queryKey: ["spending", "month", key],
    queryFn: ({ signal }) => spendingApi.month(key, signal),
  });
  const data = isQueryReady(query) && query.data?.month === key ? query.data : null;
  const [open, setOpen] = useState(false);
  const title = formatMonth(month.year, month.month).split(/\s/)[0];
  return (
    <section className={styles.block} aria-labelledby="home-month">
      <div className={styles.blockHead}>
        <h2 id="home-month">{title}</h2>
        <Link className={styles.link} to={`/v2/data/payouts?month=${month.id}`}>
          Календарь →
        </Link>
      </div>
      <button
        type="button"
        className={styles.quick}
        aria-busy={loadingIncome}
        onClick={() => setOpen(true)}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4 19h16M5 14l5-5 3 3 6-7m-6 0h6v6" />
        </svg>
        <span>
          Доходы
          <small>
            {loadingIncome
              ? "Загружаем…"
              : point?.total_actual
                ? "Зарплата, премии и выплаты"
                : "Данные неполные"}
          </small>
        </span>
        <strong className="money">{whole(point?.total_actual, "—")}</strong>
        <span aria-hidden="true">›</span>
      </button>
      <Link to={monthPath(key)} className={styles.quick}>
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M20 9H6a2 2 0 0 1 0-4h12v4M4 7v11a1 1 0 0 0 1 1h15V9m0 3h-5v4h5" />
        </svg>
        <span>
          Расходы
          <small>{data ? comparison(data) : query.isFetching ? "Загружаем…" : "Нет данных"}</small>
        </span>
        <strong className="money">
          {whole(data?.loaded ? (data.total ?? data.known_subtotal) : null, "—")}
        </strong>
        <span aria-hidden="true">›</span>
      </Link>
      {!data && !query.isFetching && (
        <button type="button" className={styles.retry} onClick={() => void query.refetch()}>
          Повторить загрузку расходов
        </button>
      )}
      <SidePanel title={`Доходы · ${title}`} open={open} onClose={() => setOpen(false)}>
        {open && loadingIncome && <UiV2WidgetState title="Загружаем доходы…" />}
        {open && !loadingIncome && (
          <>
            <strong>{moneyText(point?.total_actual, "Нет полного итога")}</strong>
            <div className={styles.pair}>
              Зарплата <b>{moneyText(point?.salary_actual, "Нет данных")}</b>
            </div>
            <div className={styles.pair}>
              Выплаченная премия <b>{moneyText(point?.bonus_net, "Нет данных")}</b>
            </div>
            <div className={styles.pair}>
              Пассивный доход <b>{moneyText(point?.passive_actual, "Нет данных")}</b>
            </div>
            <p className={styles.note}>
              Только фактические суммы за месяц. Переоценка активов сюда не входит.
            </p>
            {point?.other_net && toKopecks(point.other_net.amount) !== 0n && (
              <>
                <div className={styles.pair}>
                  Отдельно · прочие доходы <b>{moneyText(point.other_net)}</b>
                </div>
                <p className={styles.note}>
                  Часть прочих доходов может уже входить в выплаты. Отдельно к итогу их не
                  прибавляем.
                </p>
              </>
            )}
            <Link to={`/v2/income?month=${month.id}`}>Доходы и покрытие расходов →</Link>
          </>
        )}
      </SidePanel>
    </section>
  );
}

function goalProgress(goal: GoalSummary) {
  const forecast = goal.achievement_forecast;
  const progress = forecast.progress_pct;
  const rounded = percentText(progress, 1);
  const reached =
    forecast.status === "achieved" ||
    (forecast.remaining_amount && toKopecks(forecast.remaining_amount.amount) <= 0n);
  return rounded === "100,0%" && !reached ? "99,9%" : rounded;
}

export function HomeMonth({
  month,
  point,
  loadingIncome,
  loadingGoals,
  goals,
  retry,
}: MonthFactsProps & {
  loadingGoals: boolean;
  goals: GoalSummary[] | null;
  retry: () => void;
}) {
  const path = uiV2GoalsPath(month.id);
  return (
    <div className={styles.aside}>
      <MonthFacts month={month} point={point} loadingIncome={loadingIncome} />
      <section className={styles.block} aria-labelledby="goals-title" aria-busy={loadingGoals}>
        <div className={styles.blockHead}>
          <h2 id="goals-title">Цели</h2>
          <Link to={path} className={styles.link}>
            План →
          </Link>
        </div>
        {loadingGoals ? (
          <UiV2WidgetState title="Загружаем цели…" />
        ) : !goals ? (
          <UiV2WidgetState retry={retry} />
        ) : !goals.length ? (
          <p className={styles.note}>Для активных целей пока нет оценки.</p>
        ) : (
          goals.map((goal) => {
            const forecast = goal.achievement_forecast;
            const passive = goal.goal_type === "passive_income";
            return (
              <Link to={`${path}&goal=${goal.id}`} className={styles.goal} key={goal.id}>
                <span className={styles.pair}>
                  <span>
                    <b>{goal.name}</b> · {whole(goal.target_value)}
                    {passive && "/мес."}
                  </span>
                  <b>{goalProgress(goal)}</b>
                </span>
                <span aria-hidden="true" className={styles.progress}>
                  <i
                    style={{
                      width: `${Math.min(100, Math.max(0, Number(forecast.progress_pct)))}%`,
                      background: passive ? "var(--pos)" : "var(--c-bond)",
                    }}
                  />
                </span>
                {forecast.status === "partial" && (
                  <small>{forecast.warnings.join(" ") || "Частично"}</small>
                )}
              </Link>
            );
          })
        )}
      </section>
    </div>
  );
}
