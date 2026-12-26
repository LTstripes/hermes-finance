import type { Goal, GoalAchievementForecast, GoalPlanWithBase } from "../api/goals";
import { formatDate, formatMoney, formatMoneyDelta, formatMonthKey } from "../lib/format";
import { rub, toKopecks } from "../lib/money";
import { MonthMoneyInput, displayMonthNumber } from "./MonthMoneyInput";
import { moneyWholeDeltaText, moneyWholeText } from "./valueFormat";
import styles from "./UiV2Goals.module.css";

export type GoalTrialCard = {
  forecast: GoalAchievementForecast;
  selected?: boolean;
  calculator?: HTMLDivElement | null;
  choose: () => void;
};

function Scenario({
  plan,
  rate,
  passive,
}: {
  plan: GoalPlanWithBase;
  rate: string;
  passive: boolean;
}) {
  if (plan.status === "base_unavailable") return <span>Нет оценки капитала.</span>;
  if (plan.status === "achieved") {
    return <span>По известной базе сумма уже набрана.</span>;
  }
  const required = plan.deadline_status === "available" ? plan.required_contribution : null;
  const diff = plan.status !== "contribution_missing" ? plan.contribution_difference : null;
  return (
    <>
      {passive && plan.coverage !== "complete" && <span>Только по известной части капитала</span>}
      {plan.deadline_status === "passed" ? (
        <span>Срок прошёл</span>
      ) : (
        <>
          {plan.deadline_status === "absent" && <span>Срок не задан</span>}
          {plan.deadline_status === "no_contributions" && <span>До срока нет дат взносов</span>}
          {plan.deadline_status === "outside_horizon" && <span>Срок дальше 100 лет</span>}
          {required != null && (
            <div>
              Нужно к сроку
              <strong title={formatMoney(required)}>{moneyWholeText(rub(required))}/мес.</strong>
            </div>
          )}
          {plan.status === "projected" && plan.achievement_date && (
            <div>
              {passive ? "Прогноз накопления капитала" : "Прогноз при этом взносе"}
              <strong>{formatDate(plan.achievement_date)}</strong>
            </div>
          )}
          {plan.status === "not_reached" && (
            <span>При таком темпе цель за 100 лет не достигается</span>
          )}
          {required != null && diff != null && (
            <div>
              Отклонение от нужного взноса
              <strong title={formatMoneyDelta(diff)}>
                {toKopecks(diff) === 0n
                  ? "Ровно по плану"
                  : `${moneyWholeDeltaText(rub(diff))}/мес.`}
              </strong>
            </div>
          )}
        </>
      )}
      <small>
        Рост {displayMonthNumber(rate)}% в год
        {plan.first_contribution_date &&
          ` · первый взнос ${formatDate(plan.first_contribution_date)}`}
        {passive && " · при прежней отдаче капитала"}
        {passive &&
          plan.income_months_used?.some((key) => key > plan.as_of_date.slice(0, 7)) &&
          " · часть доходов после снимка"}
      </small>
    </>
  );
}

export function GoalTrial({
  card,
  goal,
  payment,
  rate,
  onPayment,
  plan,
  pending,
  error,
  retry,
  openCalculator,
}: {
  card: GoalTrialCard;
  goal: Goal;
  payment: string;
  rate: string;
  onPayment: (value: string) => void;
  plan: GoalPlanWithBase | null;
  pending: boolean;
  error: string | null;
  retry?: () => void;
  openCalculator: () => void;
}) {
  const { forecast, selected } = card;
  const passive = goal.goal_type === "passive_income";
  const noHistory = passive && forecast.passive_income_months_count === 0;
  const attained = !noHistory && forecast.status === "achieved";
  const lastIncomeMonth = passive && forecast.passive_income_months_used?.at(-1);
  const noYield =
    passive && forecast.current_value && toKopecks(forecast.current_value.amount) <= 0n;
  const canTry = !attained && !noHistory && !noYield && forecast.status !== "unavailable";
  return (
    <>
      <div className={styles.trial}>
        {canTry && (
          <label htmlFor={`trial-${goal.id}`}>
            Пробный взнос в месяц
            <MonthMoneyInput
              id={`trial-${goal.id}`}
              aria-label={`Пробный взнос для цели «${goal.name}»`}
              value={payment}
              onChange={onPayment}
              placeholder="Не задан"
            />
          </label>
        )}
        <div className={styles.result} aria-live="polite">
          {attained && lastIncomeMonth && lastIncomeMonth > forecast.as_of_date.slice(0, 7) ? (
            <>
              <strong>Цель достигнута по среднему доходу</strong>
              <small>
                Учтены и месяцы после снимка от {formatDate(forecast.as_of_date)}. Последний отчёт ·{" "}
                {formatMonthKey(lastIncomeMonth)}.
              </small>
            </>
          ) : attained ? (
            <strong>Цель достигнута на дату отчёта</strong>
          ) : noHistory ? null : noYield ? (
            <span>Для прогноза нужен положительный средний доход</span>
          ) : !canTry ? (
            <span>Нет оценки капитала для прогноза</span>
          ) : error ? (
            <span>
              {error}
              {retry && (
                <button type="button" className={styles.choose} onClick={retry}>
                  Повторить расчёт
                </button>
              )}
            </span>
          ) : pending ? (
            <span>Расчёт…</span>
          ) : plan ? (
            <Scenario plan={plan} rate={rate} passive={passive} />
          ) : !goal.target_date && !payment ? (
            <span>Срок не задан</span>
          ) : (
            <span>Недостаточно данных для оценки капитала</span>
          )}
        </div>
      </div>
      <button
        type="button"
        className={styles.choose}
        aria-pressed={selected}
        aria-controls="goal-plan"
        aria-label={`План взносов для цели «${goal.name}»`}
        onClick={openCalculator}
      >
        Калькулятор →
      </button>
    </>
  );
}
