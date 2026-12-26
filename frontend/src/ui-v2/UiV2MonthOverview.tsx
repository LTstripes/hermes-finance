import { capitalUnavailable } from "../lib/portfolioCoverage";
import { useQuery } from "@tanstack/react-query";
import { listDebts } from "../api/debts";
import { listProperties } from "../api/properties";
import { getMonthSecuritiesResult } from "../api/monthCloseWorkflow";
import { type ReactNode, useState } from "react";
import { Link } from "react-router";

import type {
  FinalMonthReview,
  MonthChecklist,
  MonthChecklistStep,
  MonthChecklistStepId,
  MonthCloseWorkflow,
} from "../api/monthCloseWorkflow";
import type { MoneyValue } from "../api/types";
import { closeOwnerActionFindings, incompleteMonthCopy } from "../components/month-close/ownerCopy";
import { PortfolioCoverageNote } from "../components/PortfolioCoverageNote";
import { formatDate, formatPercent } from "../lib/format";
import { rub, sumMoneyAmounts } from "../lib/money";
import { queryKeys } from "../queryClient";
import { ClosedMonthContributions } from "./CapitalContributions";
import { isQueryReady } from "./UiV2StateBlocks";
import { MonthSalaryTax } from "./MonthSalaryTax";
import styles from "./UiV2MonthOverview.module.css";
import {
  moneyText,
  moneyDeltaText,
  moneyTone,
  moneyWholeText,
  moneyWholeDeltaText,
} from "./valueFormat";

type StepCopy = { label: string; hint: string };

/** Section names stay the same as the month editor panels they open. */
export const MONTH_STEP_COPY: Record<MonthChecklistStepId, StepCopy> = {
  general: { label: "Снимок и общие данные", hint: "Дата снимка и источник" },
  income: { label: "Зарплата и другие доходы", hint: "Ручные поступления" },
  assets: { label: "Депозиты, накопления и деньги", hint: "Остатки и проценты" },
  liabilities: { label: "Долги, кредитка и недвижимость", hint: "Долг, ипотека и платежи" },
  positions: { label: "Счета и позиции", hint: "Количество и оценка" },
  brokers: { label: "Брокерские выписки", hint: "Загрузка и разбор источников" },
  payouts: { label: "Выплаты", hint: "Полученные и прогноз Т-Инвест" },
  budget: { label: "Расходы и план", hint: "Обязательные расходы и откладывание" },
  note: { label: "Комментарии", hint: "Пояснения к месяцу" },
  close: { label: "Закрыть месяц", hint: "Итоговая проверка" },
};

/** P order: personal data, statements before dependent positions and payouts, then notes. */
const STEP_ORDER: MonthChecklistStepId[] = [
  "general",
  "income",
  "assets",
  "liabilities",
  "budget",
  "brokers",
  "positions",
  "payouts",
  "note",
  "close",
];

const GROUPS = [
  { id: "data", title: "Данные месяца" },
  { id: "sources", title: "Выписки и портфель" },
  { id: "plan", title: "Итог" },
] as const;

const STATE_TEXT: Record<MonthChecklistStep["state"], string> = {
  done: "заполнено",
  attention: "требует решения",
  empty: "не заполнено",
  optional: "необязательно",
};

function plural(count: number, one: string, few: string, many: string): string {
  const tens = count % 100;
  const units = count % 10;
  if (tens >= 11 && tens <= 14) return many;
  if (units === 1) return one;
  if (units >= 2 && units <= 4) return few;
  return many;
}

function countText(count: number, forms: [string, string, string]): string {
  return `${count} ${plural(count, ...forms)}`;
}

const COUNT_FORMS: Partial<Record<MonthChecklistStepId, [string, string, string]>> = {
  brokers: ["файл", "файла", "файлов"],
  payouts: ["выплата", "выплаты", "выплат"],
  note: ["комментарий", "комментария", "комментариев"],
};

export function figureText(step: MonthChecklistStep): string {
  const figure = step.figure;
  if (!figure) return "—";
  if (figure.kind === "date") return formatDate(figure.day);
  if (figure.kind === "money") return moneyText(figure.amount, "—");
  const forms = COUNT_FORMS[step.id];
  return figure.count == null ? "—" : forms ? countText(figure.count, forms) : String(figure.count);
}

function hintText(
  step: MonthChecklistStep | undefined,
  id: MonthChecklistStepId,
  closed: boolean,
): string {
  const base = MONTH_STEP_COPY[id].hint;
  if (!step) return base;
  if (closed) {
    return step.remark_count
      ? countText(step.remark_count, ["замечание", "замечания", "замечаний"])
      : base;
  }
  if (step.has_templates) return "Перенесено из другого месяца — подтверди или измени";
  if (step.state === "attention") {
    const count = step.remark_count ?? step.attention_count;
    return `${countText(count, ["замечание", "замечания", "замечаний"])} ${count === 1 ? "требует" : "требуют"} решения`;
  }
  if (step.state === "empty") return "Не заполнено";
  if (step.state === "optional") return "Необязательно";
  const secondary = step.secondary_count;
  if (secondary == null) return base;
  if (id === "positions") return countText(secondary, ["позиция", "позиции", "позиций"]);
  if (id === "budget") return countText(secondary, ["статья", "статьи", "статей"]);
  if (id === "payouts")
    return secondary
      ? `Ожидается ещё ${countText(secondary, ["выплата", "выплаты", "выплат"])}`
      : base;
  return base;
}

function presentationState(state: MonthChecklistStep["state"] | undefined, closed: boolean) {
  return closed && state === "attention" ? "noted" : state;
}

function stateText(state: MonthChecklistStep["state"], closed: boolean) {
  return closed && state === "attention" ? "есть замечания" : STATE_TEXT[state];
}

function StateMark({
  state,
  closed = false,
}: {
  state: MonthChecklistStep["state"] | undefined;
  closed?: boolean;
}) {
  const symbol = state === "done" ? "✓" : state === "attention" ? (closed ? "·" : "!") : "";
  return (
    <span
      aria-hidden="true"
      className={styles.mark}
      data-state={presentationState(state, closed) ?? "unknown"}
    >
      {symbol}
    </span>
  );
}

function stepsById(checklist: MonthChecklist | undefined) {
  return new Map(checklist?.steps.map((step) => [step.id, step]) ?? []);
}

/** The checklist owns this state; missing or attention states are not empty. */
export function isIncompleteMonthDraft(workflow: MonthCloseWorkflow): boolean {
  return (
    workflow.month.status === "draft" &&
    workflow.checklist?.steps.find((step) => step.id === "brokers")?.state === "empty"
  );
}

export function MonthReadiness({ checklist }: { checklist: MonthChecklist | undefined }) {
  if (!checklist || !checklist.total_count) return null;
  return (
    <div className={styles.bannerBody}>
      <strong>
        Готово {checklist.completed_count} из {checklist.total_count}
      </strong>
      <progress
        aria-label="Готовность разделов месяца"
        className={styles.progress}
        value={checklist.completed_count}
        max={checklist.total_count}
      />
    </div>
  );
}

/** Compact section strip while one section is open. */
export function MonthStepStrip({
  checklist,
  current,
  pathFor,
  closed = false,
}: {
  checklist: MonthChecklist | undefined;
  current: string | null;
  pathFor: (panel: string) => string;
  closed?: boolean;
}) {
  const steps = stepsById(checklist);
  return (
    <nav aria-label="Разделы месяца" className={styles.strip}>
      {STEP_ORDER.map((id) => {
        const step = steps.get(id);
        return (
          <Link
            aria-current={current === id ? "page" : undefined}
            className={styles.stripItem}
            data-state={presentationState(step?.state, closed) ?? "unknown"}
            key={id}
            to={pathFor(id)}
          >
            {id === "close" ? null : <StateMark state={step?.state} closed={closed} />}
            {id === "close" && closed ? "Итоги" : MONTH_STEP_COPY[id].label}
            {closed && step?.remark_count ? (
              <span>{countText(step.remark_count, ["замечание", "замечания", "замечаний"])}</span>
            ) : null}
            {!closed && step && id !== "close" ? (
              <span className={styles.visuallyHidden}>, {stateText(step.state, closed)}</span>
            ) : null}
          </Link>
        );
      })}
    </nav>
  );
}

function Kpi({
  label,
  value,
  note,
  tone,
  extra,
  title,
}: {
  title?: string;
  label: string;
  value: string;
  note?: ReactNode;
  tone?: "positive" | "negative" | "neutral";
  /** A backend coverage marker shown once, under the value it qualifies. */
  extra?: ReactNode;
}) {
  return (
    <div className={styles.kpi}>
      <dt>{label}</dt>
      <dd className={styles.kpiValue} title={title}>
        {value}
      </dd>
      {note ? (
        <dd className={styles.kpiNote} data-tone={tone ?? "neutral"}>
          {note}
        </dd>
      ) : null}
      {extra ? <dd className={styles.kpiNote}>{extra}</dd> : null}
    </div>
  );
}

function deltaNote(value: MoneyValue | null | undefined, suffix: string, whole = false) {
  if (!value) return { note: undefined, tone: undefined };
  return {
    note: `${(whole ? moneyWholeDeltaText : moneyDeltaText)(value)} ${suffix}`,
    tone: moneyTone(value),
  };
}

function LazySecuritiesKpi({ monthId }: { monthId: number }) {
  const query = useQuery({
    queryKey: ["month-close-workflow", monthId, "securities-result"],
    queryFn: ({ signal }) => getMonthSecuritiesResult(monthId, signal),
    retry: false,
  });
  const result = query.isError ? undefined : query.data;
  return (
    <Kpi
      label="Результат бумаг за месяц"
      extra="По выпискам · без вкладов и физического золота"
      value={query.isPending ? "…" : result?.amount ? moneyWholeDeltaText(result.amount) : "—"}
      title={result?.amount ? moneyText(result.amount) : undefined}
      tone={result?.amount ? moneyTone(result.amount) : "neutral"}
      note={
        query.isError
          ? "Не удалось загрузить результат"
          : query.isPending
            ? undefined
            : !result?.amount
              ? "недостаточно данных за месяц"
              : result.status === "partial"
                ? "известная часть"
                : result.status === "provisional"
                  ? "оценка по выпискам"
                  : undefined
      }
    />
  );
}

export function MonthKpis({
  workflow,
  variant = "overview",
}: {
  workflow: MonthCloseWorkflow;
  variant?: "overview" | "close";
}) {
  const review = workflow.final_review;
  if (!review.available) return null;
  const { kpis } = review;
  const incomplete = isIncompleteMonthDraft(workflow);
  const whole = variant === "overview" || workflow.month.status === "closed";
  const display = whole ? moneyWholeText : moneyText;
  const coverage = kpis.portfolio_source_coverage;
  const capitalUnknown = capitalUnavailable(coverage);
  const partial =
    workflow.month.status === "draft" &&
    (coverage?.status === "partial" || kpis.liquid_capital_delta_coverage?.status === "partial");
  const capital =
    capitalUnknown || capitalUnavailable(kpis.liquid_capital_delta_coverage)
      ? deltaNote(null, "")
      : partial
        ? {
            note:
              coverage?.status === "partial" ? "известная часть капитала" : "нет полного сравнения",
          }
        : deltaNote(kpis.liquid_capital_delta, "за месяц", whole);
  const passive = deltaNote(kpis.passive_income_delta, "к прошлому месяцу", whole);
  const budget = workflow.checklist?.steps.find((step) => step.id === "budget");
  const noExpenseRows = workflow.checklist?.expenses.mandatory_items.length === 0;
  const securities = workflow.checklist?.securities_result;
  const articles =
    budget?.secondary_count != null
      ? countText(budget.secondary_count, ["статья", "статьи", "статей"])
      : undefined;
  return (
    <dl
      aria-label={variant === "close" ? "Итоги месяца" : "Итог месяца"}
      className={styles.kpis}
      data-securities={
        variant === "overview" && (securities || workflow.checklist?.has_statement_positions)
          ? "true"
          : undefined
      }
      data-incomplete-close={variant === "close" && incomplete ? "true" : undefined}
    >
      <Kpi
        label="Ликвидный капитал"
        title={capitalUnknown ? undefined : moneyText(kpis.liquid_capital_net)}
        value={capitalUnknown ? "—" : display(kpis.liquid_capital_net)}
        {...(incomplete ? { note: "неполный · без брокерских счетов" } : capital)}
        extra={
          !incomplete && coverage ? (
            <PortfolioCoverageNote
              coverage={coverage}
              month={{ year: workflow.month.year, month: workflow.month.month }}
            />
          ) : undefined
        }
      />
      <Kpi
        label="Пассивный доход"
        title={incomplete ? undefined : moneyText(kpis.passive_income_actual)}
        value={incomplete ? "—" : display(kpis.passive_income_actual)}
        {...(incomplete ? { note: "после загрузки выписок" } : passive)}
      />
      {variant === "close" ? (
        <Kpi label="Инвестиции" value={moneyText(review.investments.market_value)} />
      ) : null}
      {variant === "overview" && workflow.checklist?.has_statement_positions ? (
        <LazySecuritiesKpi monthId={workflow.month.id} />
      ) : null}
      {variant === "overview" && securities ? (
        <Kpi
          label="Результат бумаг за месяц"
          extra="По выпискам · без вкладов и физического золота"
          title={securities.amount ? moneyText(securities.amount) : undefined}
          value={securities.amount ? moneyWholeDeltaText(securities.amount) : "—"}
          tone={securities.amount ? moneyTone(securities.amount) : "neutral"}
          note={
            securities.amount
              ? securities.status === "partial"
                ? "известная часть"
                : securities.status === "provisional"
                  ? "оценка по выпискам"
                  : undefined
              : "недостаточно данных за месяц"
          }
        />
      ) : null}
      {variant === "overview" || (kpis.mandatory_expenses != null && !noExpenseRows) ? (
        <Kpi
          label="Обязательные расходы"
          title={noExpenseRows ? undefined : moneyText(kpis.mandatory_expenses)}
          // No mandatory rows at all is "not entered", not a measured zero.
          value={noExpenseRows ? "—" : display(kpis.mandatory_expenses)}
          note={noExpenseRows ? "не заполнено" : articles}
        />
      ) : null}
      {variant === "overview" || incomplete ? (
        <Kpi
          label="Покрытие расходов"
          value={incomplete ? "—" : formatPercent(kpis.mandatory_expense_coverage_pct)}
          note={incomplete ? "после загрузки выписок" : "пассивным доходом, по прогнозу"}
        />
      ) : null}
    </dl>
  );
}

function ClosedLiabilities({
  id,
  totals,
}: {
  id: number;
  totals: FinalMonthReview["debts_and_property"];
}) {
  const debts = useQuery({
    queryKey: queryKeys.debts(id),
    queryFn: ({ signal }) => listDebts(id, signal),
    enabled: totals.debt_row_count > 0,
  });
  const properties = useQuery({
    queryKey: queryKeys.properties(id),
    queryFn: ({ signal }) => listProperties(id, signal),
    enabled: totals.property_row_count > 0,
  });
  // The checklist total includes non-card debts. Only actual card rows can
  // confirm a zero on a card. Property balances do not include the payment.
  const rows =
    isQueryReady(debts) &&
    debts.data?.length === totals.debt_row_count &&
    debts.data.every((row) => row.reporting_month_id === id && row.current_balance?.amount) &&
    sumMoneyAmounts(debts.data.map((row) => row.current_balance.amount)) ===
      totals.debt_total?.amount
      ? debts.data
      : [];
  const cards = rows.filter((row) => row.debt_type === "credit_card");
  const payments =
    isQueryReady(properties) &&
    properties.data?.length === totals.property_row_count &&
    properties.data.every((row) => row.reporting_month_id === id && row.monthly_payment?.amount) &&
    sumMoneyAmounts(properties.data.map((row) => row.mortgage_balance.amount)) ===
      totals.mortgage_balance?.amount &&
    sumMoneyAmounts(properties.data.map((row) => row.estimated_value.amount)) ===
      totals.property_value?.amount
      ? rub(sumMoneyAmounts(properties.data.map((row) => row.monthly_payment.amount)))
      : null;
  function fact(label: string, value: MoneyValue | null, loading = false) {
    return (
      <span>
        {label}{" "}
        <b title={value ? moneyText(value) : undefined}>
          {loading ? "…" : moneyWholeText(value, "—")}
        </b>
      </span>
    );
  }
  return (
    <span className={styles.debtFigures}>
      {totals.debt_row_count > cards.length && fact("Долги без ипотеки", totals.debt_total)}
      {cards.length > 0 &&
        fact(
          cards.length === rows.length ? "Долг по кредитке" : "Из них по кредитке",
          rub(sumMoneyAmounts(cards.map((row) => row.current_balance.amount))),
        )}
      {totals.property_row_count > 0 && (
        <>
          {fact("Остаток ипотеки", totals.mortgage_balance)}
          {fact("Платёж по договору", payments, properties.isFetching)}
          {fact("Стоимость недвижимости", totals.property_value)}
        </>
      )}
    </span>
  );
}

function ExpenseBars({ checklist }: { checklist: MonthChecklist }) {
  const { mandatory_items: items, mandatory_total: total, other_total: other } = checklist.expenses;
  if (items.length === 0) return null;
  // Bar length only: the amounts themselves stay backend strings.
  const max = Math.max(...items.map((item) => Math.abs(Number(item.amount.amount)) || 0), 0);
  const hasOther = moneyTone(other) !== "neutral";
  return (
    <section aria-labelledby="month-expenses-title" className={styles.expenses}>
      <p className={styles.eyebrow}>Расходы</p>
      <h2 id="month-expenses-title">Обязательные расходы</h2>
      <ul className={styles.bars}>
        {items.map((item) => {
          const share = max > 0 ? Math.abs(Number(item.amount.amount)) / max : 0;
          return (
            <li key={item.category}>
              <span className={styles.barLabel}>{item.category}</span>
              <span aria-hidden="true" className={styles.barTrack}>
                <span
                  className={styles.barFill}
                  style={{ width: `${Math.max(share * 100, share > 0 ? 2 : 0)}%` }}
                />
              </span>
              <span className={styles.barValue}>{moneyText(item.amount)}</span>
            </li>
          );
        })}
        <li className={styles.barTotal}>
          <span className={styles.barLabel}>Итого</span>
          <span aria-hidden="true" />
          <span className={styles.barValue}>{moneyText(total)}</span>
        </li>
      </ul>
      {hasOther ? (
        <p className={styles.otherExpenses}>
          Прочие расходы {moneyText(other)} в покрытие не входят.
        </p>
      ) : null}
    </section>
  );
}

function CloseBanner({
  workflow,
  pathFor,
}: {
  workflow: MonthCloseWorkflow;
  pathFor: (panel: string) => string;
}) {
  const checklist = workflow.checklist;
  const closed = workflow.month.status === "closed";
  const findings =
    checklist?.remarks ??
    (workflow.final_review.available
      ? closeOwnerActionFindings(workflow.final_review.close_readiness.items).filter(
          (item) => item.severity === "hard_blocker" || item.severity === "warning",
        )
      : []);
  const blockerCount = checklist
    ? findings.filter((item) => item.severity === "hard_blocker").length
    : workflow.final_review.available
      ? findings.filter((item) => item.severity === "hard_blocker").length
      : workflow.readiness.hard_blocker_count;
  const warningCount = checklist
    ? findings.filter((item) => item.severity === "warning").length
    : workflow.final_review.available
      ? findings.filter((item) => item.severity === "warning").length
      : workflow.readiness.warning_count;
  if (closed) {
    const count = blockerCount + warningCount;
    return (
      <div className={styles.banner} data-state="closed">
        <StateMark state="done" />
        <div>
          <strong>Месяц закрыт</strong>
          {count ? <p>Закрыт с замечаниями: {count}</p> : null}
        </div>
        <Link className={styles.secondaryAction} to={pathFor("close")}>
          Итоги и замечания
        </Link>
      </div>
    );
  }
  const readiness = workflow.readiness;
  const incomplete = isIncompleteMonthDraft(workflow);
  const reason = incomplete
    ? incompleteMonthCopy(workflow)
    : blockerCount
      ? `Закрытие заблокировано: ${blockerCount}`
      : warningCount
        ? `Есть замечания: ${warningCount}. Закрыть можно, они сохранятся.`
        : "Закрытие не подтверждает полноту данных.";
  return (
    <div className={styles.banner} data-state="open">
      <div className={styles.bannerBody}>
        {checklist?.total_count ? (
          <MonthReadiness checklist={checklist} />
        ) : (
          <strong>Итоговая проверка</strong>
        )}
        <p>{reason}</p>
        {blockerCount > 0 ? <p>Мешает закрыть: {blockerCount}</p> : null}
        {warningCount > 0 ? <p>Замечания: {warningCount}</p> : null}
      </div>
      <Link
        className={incomplete ? styles.secondaryAction : styles.primaryAction}
        data-blocked={readiness.can_close ? undefined : "true"}
        to={pathFor("close")}
      >
        Закрыть месяц
      </Link>
    </div>
  );
}

/** Month as a report: the month result first, then the sections checklist. */
export function MonthOverview({
  workflow,
  pathFor,
}: {
  workflow: MonthCloseWorkflow;
  pathFor: (panel: string) => string;
}) {
  const checklist = workflow.checklist;
  const steps = stepsById(checklist);
  const closed = workflow.month.status === "closed";
  const hasExpenses = Boolean(checklist?.expenses.mandatory_items.length);
  const review = closed && workflow.final_review.available ? workflow.final_review : null;
  const kpis = review?.kpis;
  const liabilities = review?.debts_and_property;
  const unfinished = closed
    ? []
    : STEP_ORDER.map((id) => steps.get(id)).filter(
        (step): step is MonthChecklistStep =>
          step != null &&
          step.id !== "close" &&
          (step.state === "empty" || step.state === "attention"),
      );
  const [filteredMonth, setFilteredMonth] = useState<number | null>(null);
  const onlyUnfinished = unfinished.length > 0 && filteredMonth === workflow.month.id;
  const visibleSteps = onlyUnfinished ? unfinished.map((step) => step.id) : STEP_ORDER;
  const allDone =
    checklist != null &&
    checklist.completed_count === checklist.total_count &&
    checklist.attention_count === 0;
  const title = closed
    ? allDone
      ? "Все шаги выполнены"
      : "Разделы месяца"
    : checklist?.attention_count
      ? "Что требует решения"
      : "Что осталось сделать";
  return (
    <div className={styles.overview} data-testid="v2-close-workspace">
      <MonthKpis workflow={workflow} />
      {kpis?.liquid_capital_net &&
        kpis.liquid_capital_delta &&
        workflow.month.snapshot_date &&
        !capitalUnavailable(kpis.portfolio_source_coverage) &&
        !capitalUnavailable(kpis.liquid_capital_delta_coverage) && (
          <ClosedMonthContributions
            key={workflow.month.id}
            id={workflow.month.id}
            date={workflow.month.snapshot_date}
            end={kpis.liquid_capital_net}
            change={kpis.liquid_capital_delta}
          />
        )}
      <div className={styles.columns} data-side={hasExpenses ? "true" : undefined}>
        <nav aria-label="Разделы месяца" className={styles.checklist}>
          {!closed ? (
            <div className={styles.checklistHead}>
              <p className={styles.eyebrow}>Закрытие месяца</p>
              {unfinished.length > 0 && (
                <button
                  type="button"
                  className={styles.filter}
                  aria-pressed={onlyUnfinished}
                  onClick={() => setFilteredMonth(onlyUnfinished ? null : workflow.month.id)}
                >
                  Только незавершённые · {unfinished.length}
                </button>
              )}
              <h2 id="month-checklist-title">{title}</h2>
            </div>
          ) : null}
          {GROUPS.filter(
            (group) => !onlyUnfinished || unfinished.some((step) => step.group === group.id),
          ).map((group) => (
            <section aria-label={group.title} className={styles.group} key={group.id}>
              {closed ? (
                <h2 className={styles.eyebrow}>{group.title}</h2>
              ) : (
                <h3 className={styles.eyebrow}>{group.title}</h3>
              )}
              <ul>
                {visibleSteps
                  .filter((id) =>
                    steps.size ? steps.get(id)?.group === group.id : DEFAULT_GROUP[id] === group.id,
                  )
                  .map((id) => {
                    const step = steps.get(id);
                    const debtDetail =
                      id === "liabilities" &&
                      liabilities?.available &&
                      (liabilities.debt_row_count > 0 || liabilities.property_row_count > 0);
                    return (
                      <li key={id}>
                        <Link
                          className={styles.row}
                          data-state={presentationState(step?.state, closed) ?? "unknown"}
                          to={pathFor(id)}
                        >
                          <StateMark state={step?.state} closed={closed} />
                          <span className={styles.rowText}>
                            <span className={styles.rowTitle}>
                              {id === "close" && closed ? "Итоги" : MONTH_STEP_COPY[id].label}
                            </span>
                            {(!debtDetail || !!step?.remark_count) && (
                              <span className={styles.rowHint}>{hintText(step, id, closed)}</span>
                            )}
                          </span>
                          {debtDetail ? (
                            <ClosedLiabilities id={workflow.month.id} totals={liabilities} />
                          ) : step ? (
                            <span
                              className={styles.rowFigure}
                              data-unconfirmed={!closed && step.has_templates ? "true" : undefined}
                              title={
                                step.figure?.kind === "money"
                                  ? moneyText(step.figure.amount)
                                  : undefined
                              }
                            >
                              {step.figure?.kind === "money"
                                ? moneyWholeText(step.figure.amount, "—")
                                : figureText(step)}
                            </span>
                          ) : null}
                          {!closed && step ? (
                            <span className={styles.visuallyHidden}>
                              , {stateText(step.state, closed)}
                            </span>
                          ) : null}
                          <span aria-hidden="true" className={styles.chevron}>
                            ›
                          </span>
                        </Link>
                        {id === "income" ? <MonthSalaryTax monthId={workflow.month.id} /> : null}
                      </li>
                    );
                  })}
              </ul>
            </section>
          ))}
          <CloseBanner pathFor={pathFor} workflow={workflow} />
        </nav>
        {checklist && hasExpenses ? (
          <aside className={styles.side}>
            <ExpenseBars checklist={checklist} />
          </aside>
        ) : null}
      </div>
    </div>
  );
}

const DEFAULT_GROUP: Record<MonthChecklistStepId, MonthChecklistStep["group"]> = {
  general: "data",
  income: "data",
  assets: "data",
  liabilities: "data",
  budget: "data",
  brokers: "sources",
  positions: "sources",
  payouts: "sources",
  note: "plan",
  close: "close",
};
