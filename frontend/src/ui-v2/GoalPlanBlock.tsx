import { type ReactNode, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { formatApiError } from "../api/client";
import { type Goal, type GoalPlan, type GoalPlanWithBase, getGoalPlan } from "../api/goals";
import { DataValue, Field, Input } from "../components/ui";
import { formatDate, formatMonthKey, formatPercent } from "../lib/format";
import { fromKopecks, moneySharePercent, normalizeMoneyInput, rub, toKopecks } from "../lib/money";
import { GoalPlanChart } from "./GoalPlanChart";
import { GoalTrial, type GoalTrialCard } from "./GoalTrial";
import { MonthMoneyInput } from "./MonthMoneyInput";
import { moneyWholeText } from "./valueFormat";

const money = (amount: string) => moneyWholeText(rub(amount));

function firstDate(value: string): string | null {
  if (!value) return "";
  const match = /^(\d{2})\.(\d{2})\.(\d{4})$/.exec(value);
  if (!match) return null;
  const iso = `${match[3]}-${match[2]}-${match[1]}`;
  const date = new Date(`${iso}T00:00:00Z`);
  return Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== iso ? null : iso;
}

export function GoalPlanBlock({
  goal,
  monthId,
  currentIncome,
  details,
  card,
}: {
  goal: Goal;
  monthId: number;
  currentIncome?: string | null;
  details?: ReactNode;
  card?: GoalTrialCard;
}) {
  const passive = goal.goal_type === "passive_income";
  const [open, setOpen] = useState(true);
  const [payment, setPayment] = useState("");
  const [rate, setRate] = useState("0");
  const [first, setFirst] = useState("");
  const [plan, setPlan] = useState<GoalPlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState<{ parameters: Record<string, string> } | null>(null);
  const normalizedPayment = normalizeMoneyInput(payment);
  const normalizedRate = normalizeMoneyInput(rate);
  const normalizedFirst = firstDate(first);
  const inputError =
    payment !== "" && (normalizedPayment === null || toKopecks(normalizedPayment) < 0n)
      ? "Введи взнос от 0 ₽, не больше двух знаков после запятой."
      : normalizedRate === null ||
          toKopecks(normalizedRate) < 0n ||
          toKopecks(normalizedRate) > 10000n
        ? "Введи доходность от 0 до 100%."
        : normalizedFirst === null
          ? "Введи дату в формате ДД.ММ.ГГГГ."
          : null;
  const parameters = useMemo(() => {
    const values: Record<string, string> = { annual_rate_pct: normalizedRate ?? "0" };
    if (normalizedPayment !== null) values.monthly_contribution = normalizedPayment;
    if (normalizedFirst) values.first_contribution_date = normalizedFirst;
    return values;
  }, [normalizedRate, normalizedPayment, normalizedFirst]);
  const requiresPlan = card
    ? card.selected ||
      (card.forecast.status !== "achieved" && (!!goal.target_date || payment !== ""))
    : open;
  useEffect(() => {
    setPlan(null);
    setError(null);
    if (!requiresPlan || inputError) return;
    const controller = new AbortController();
    const timer = setTimeout(
      () => {
        void getGoalPlan(goal.id, monthId, parameters, controller.signal)
          .then((result) => {
            if (controller.signal.aborted) return;
            if (
              result.status !== "unsupported" &&
              result.reporting_month_id != null &&
              result.reporting_month_id !== monthId
            ) {
              setError("Пришёл расчёт за другой месяц. Обнови данные.");
              return;
            }
            setPlan(result);
          })
          .catch((reason) => {
            if (!controller.signal.aborted) setError(formatApiError(reason));
          });
      },
      retry?.parameters === parameters ? 0 : 250,
    );
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [requiresPlan, goal.id, monthId, parameters, inputError, retry]);

  if (plan?.status === "unsupported") return null;
  const visiblePlan = inputError ? null : plan;
  const projection = passive
    ? visiblePlan?.capital_plan && visiblePlan.required_capital != null
      ? { ...visiblePlan, ...visiblePlan.capital_plan }
      : null
    : visiblePlan;
  const capitalTarget = passive ? visiblePlan?.required_capital : goal.target_value.amount;
  const remaining =
    (!card || passive) && capitalTarget != null && projection?.base_capital != null
      ? toKopecks(capitalTarget) - toKopecks(projection.base_capital)
      : null;
  const content = (!card || card.selected) && open && (
    <>
      {inputError || error ? <p role="alert">{inputError ?? error}</p> : null}
      {!inputError && !error && !visiblePlan ? <p role="status">Расчёт…</p> : null}
      {visiblePlan ? (
        visiblePlan.status === "base_unavailable" ? (
          <>
            <p>{visiblePlan.warning ?? "Нет базы для расчёта."}</p>
            <details className="goal-plan-more">
              <summary>Подробнее</summary>
              {details}
            </details>
          </>
        ) : (
          <>
            {visiblePlan.coverage !== "complete" ? (
              <p className="goal-plan-note">Расчёт по известной части капитала: данные неполные.</p>
            ) : null}
            {passive && <PassiveEstimate plan={visiblePlan} currentIncome={currentIncome} />}
            {projection && capitalTarget != null && (
              <>
                <PlanResult plan={projection} payment={normalizedPayment} remaining={remaining} />
                {projection.trajectory?.length &&
                projection.base_capital !== null &&
                projection.deadline_status !== "passed" ? (
                  <GoalPlanChart
                    plan={projection}
                    goal={{ ...goal, target_value: rub(capitalTarget) }}
                  />
                ) : null}
              </>
            )}
            <details className="goal-plan-more">
              <summary>Подробнее</summary>
              <div className="goal-plan-explanation">
                {details}
                <p>
                  База на {formatDate(visiblePlan.as_of_date)}: ликвидные активы{" "}
                  {visiblePlan.components.liquid_assets === null
                    ? "—"
                    : money(visiblePlan.components.liquid_assets)}{" "}
                  минус включённые долги {money(visiblePlan.components.included_debts)}.
                  Недвижимость исключена; сохранённые снимки выбранного месяца. Покрытие не
                  подтверждает актуальность каждой оценки.
                </p>
                {passive ? (
                  <>
                    <p>
                      Отдача = фактический среднемесячный чистый пассивный доход × 12 / ликвидный
                      капитал. Оценка предполагает сохранение текущей отдачи.
                    </p>
                    {visiblePlan.income_months_used?.length ? (
                      <p>
                        Месяцы дохода:{" "}
                        {visiblePlan.income_months_used
                          .map((month) => formatMonthKey(month))
                          .join(", ")}
                        .
                      </p>
                    ) : null}
                  </>
                ) : null}
                {projection && (
                  <>
                    <p>
                      Рост применяется ко всей базе, включая отрицательный капитал; начисление раз в
                      месяц перед взносом. Без выбранной даты первый взнос —{" "}
                      {projection.first_contribution_date
                        ? formatDate(projection.first_contribution_date)
                        : "первый день месяца после снимка"}
                      . Следующие — в тот же день, в коротком месяце — в последний день.
                    </p>
                    {projection.required_contribution != null ? (
                      <p>
                        До срока: {projection.remaining_contributions} взносов.{" "}
                        {projection.last_required_contribution != null
                          ? `Последний необходимый взнос: ${money(projection.last_required_contribution)}.`
                          : null}
                      </p>
                    ) : null}
                    {projection.trajectory?.length ? (
                      <div className="goal-plan-table-scroll">
                        <table className="goal-plan-table">
                          <caption>Помесячные взносы</caption>
                          <thead>
                            <tr>
                              <th>Дата взноса</th>
                              <th>Капитал после взноса</th>
                            </tr>
                          </thead>
                          <tbody>
                            {projection.trajectory.map((point) => (
                              <tr key={point.date}>
                                <td className="num">{formatDate(point.date)}</td>
                                <td className="num">{money(point.capital)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : null}
                  </>
                )}
              </div>
            </details>
          </>
        )
      ) : null}
    </>
  );
  const calculator = (
    <details
      className="goal-card__details goal-plan"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>План достижения</summary>
      <p className="goal-plan-note">
        Пробный расчёт без записи операций. Взнос по выбранной дате, доходность капитала задаёшь сам
        (0% — без роста).
        {passive &&
          " Рассчитываем срок накопления капитала при прежней отдаче выплат. Фактический прогресс цели от этого не меняется."}
      </p>
      <div className="goal-plan-fields">
        <Field label="Взнос в месяц" htmlFor={`payment-${goal.id}`}>
          <MonthMoneyInput id={`payment-${goal.id}`} value={payment} onChange={setPayment} />
        </Field>
        <Field label="Доходность в год" htmlFor={`rate-${goal.id}`}>
          <MonthMoneyInput id={`rate-${goal.id}`} value={rate} onChange={setRate} suffix="%" />
        </Field>
        <Field label="Первый взнос" htmlFor={`first-${goal.id}`}>
          <Input
            id={`first-${goal.id}`}
            type="text"
            inputMode="numeric"
            placeholder="ДД.ММ.ГГГГ"
            maxLength={10}
            value={first}
            onChange={(event) => setFirst(event.target.value)}
          />
        </Field>
      </div>
      <div aria-live="polite">{content}</div>
    </details>
  );
  if (!card) return calculator;
  // Each card owns its trial inputs and one read. Only the selected one mounts the
  // expanded calculator below the grid, without a second request or copied state.
  return (
    <>
      <GoalTrial
        card={card}
        goal={goal}
        payment={payment}
        rate={rate}
        onPayment={setPayment}
        plan={projection}
        pending={!!requiresPlan && !visiblePlan}
        error={inputError ?? error}
        retry={error ? () => setRetry({ parameters }) : undefined}
        openCalculator={() => {
          setOpen(true);
          if (!card.selected) card.choose();
          requestAnimationFrame(() => document.getElementById("goal-plan-title")?.focus());
        }}
      />
      {card.selected && card.calculator && createPortal(calculator, card.calculator)}
    </>
  );
}

function PlanResult({
  plan,
  payment,
  remaining,
}: {
  plan: GoalPlanWithBase;
  payment: string | null;
  remaining: bigint | null;
}) {
  const state =
    plan.status === "achieved"
      ? "Цель уже достигнута по базе."
      : plan.deadline_status === "passed"
        ? "Срок цели прошёл."
        : plan.status === "not_reached"
          ? "При этих условиях цель не достигается за 100 лет."
          : plan.status === "contribution_missing"
            ? "Введи взнос в месяц (0 — без взносов)."
            : null;
  const stateMessage = state ? (
    <p className="goal-plan-state" role="status">
      {state}
    </p>
  ) : null;
  if (plan.status === "achieved" || plan.deadline_status === "passed") return stateMessage;
  const difference = plan.contribution_difference;
  const negative = difference != null && toKopecks(difference) < 0n;
  const hasValues = plan.achievement_date || plan.required_contribution != null || payment !== null;
  return (
    <>
      {stateMessage}
      {hasValues ? (
        <div className="goal-card__values goal-plan-results">
          {plan.achievement_date ? (
            <DataValue
              label="Ориентир"
              value={new Intl.DateTimeFormat("ru-RU", {
                month: "long",
                year: "numeric",
                timeZone: "UTC",
              })
                .format(new Date(`${plan.achievement_date}T00:00:00Z`))
                .replace(/\s*г\.$/, "")}
            />
          ) : null}
          {plan.required_contribution != null ? (
            <DataValue
              label="Нужно в месяц к сроку"
              value={money(plan.required_contribution)}
              meta={
                plan.last_required_contribution != null
                  ? `Последний взнос: ${money(plan.last_required_contribution)}`
                  : undefined
              }
            />
          ) : null}
          {remaining != null && remaining > 0n && (
            <DataValue label="Осталось накопить" value={money(fromKopecks(remaining))} />
          )}
          {payment !== null ? (
            <DataValue
              label="Твой взнос"
              value={money(payment)}
              meta={
                difference != null ? (
                  <span className={negative ? "goal-plan-shortfall" : "goal-plan-surplus"}>
                    {negative
                      ? `не хватает ${money(difference.slice(1))} в месяц`
                      : toKopecks(difference) === 0n
                        ? "Достаточно к сроку"
                        : `+${money(difference)} запаса`}
                  </span>
                ) : undefined
              }
            />
          ) : null}
        </div>
      ) : null}
      {plan.deadline_status === "absent" ? (
        <p className="goal-plan-note">Срок цели не задан.</p>
      ) : null}
      {plan.deadline_status === "no_contributions" ? (
        <p className="goal-plan-note">До срока нет дат взносов.</p>
      ) : null}
      {plan.deadline_status === "outside_horizon" ? (
        <p className="goal-plan-note">Срок цели дальше горизонта расчёта в 100 лет.</p>
      ) : null}
    </>
  );
}

function PassiveEstimate({
  plan,
  currentIncome,
}: {
  plan: GoalPlanWithBase;
  currentIncome?: string | null;
}) {
  if (plan.required_capital == null) return <p>Недостаточно данных для оценки нужного капитала.</p>;
  const yieldPct =
    currentIncome != null &&
    plan.base_capital != null &&
    toKopecks(plan.base_capital) > 0n &&
    toKopecks(currentIncome) > 0n
      ? moneySharePercent(fromKopecks(toKopecks(currentIncome) * 12n), plan.base_capital, 1)
      : null;
  return (
    <>
      <div className="goal-card__values goal-plan-results">
        <DataValue label="Нужный капитал" value={`≈ ${money(plan.required_capital)}`} />
      </div>
      <p className="goal-plan-note">
        Капитал на {formatDate(plan.as_of_date)}.{" "}
        {plan.income_months_used?.length
          ? `История дохода по ${formatMonthKey(plan.income_months_used[plan.income_months_used.length - 1])}.`
          : ""}
        {plan.income_months_used?.some((month) => month > plan.as_of_date.slice(0, 7)) &&
          " В среднем есть месяцы после даты капитала."}
      </p>
      <p className="goal-plan-note">
        {yieldPct !== null
          ? `При текущей отдаче ${formatPercent(yieldPct, { digits: 1 })} в год, `
          : "При текущей отдаче капитала, "}
        доход за {plan.income_months_count} из 12 мес.
      </p>
    </>
  );
}
