import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useMemo } from "react";
import { Link } from "react-router";

import { getCapitalComposition, getClosedReportComparison } from "../api/analytics";
import { type GoalSummary, listGoalSummary } from "../api/goals";
import { useMonthCloseWorkflow } from "../api/monthCloseWorkflow";
import { listMonths } from "../api/months";
import type { CapitalCompositionPoint, ClosedReportComparison, ReportingMonth } from "../api/types";
import type { TotalIncome } from "../api/totalIncome";
import { isGuidedCloseStepId } from "../components/month-close/navigation";
import { PortfolioCoverageNote } from "../components/PortfolioCoverageNote";
import { HelpTip } from "../components/ui";
import { formatMonth, shortMonthLabel } from "../lib/format";
import { moneyToChartNumber } from "../lib/money";
import { capitalUnavailable } from "../lib/portfolioCoverage";
import { queryKeys } from "../queryClient";
import { CapitalGrowthHistory } from "./CapitalGrowthHistory";
import { ClosedReportTitle } from "./ClosedReportTitle";
import { HistoricalCapitalStrip, HomeCapitalStrip } from "./HomeCapitalStrip";
import { HomeGrowthSources, useHomeGrowthSources } from "./HomeGrowthSources";
import { HomeInvestmentResults } from "./HomeInvestmentResults";
import { HomeMonth } from "./HomeMonth";
import { incomeTotal } from "./incomeQueries";
import { MetricStrip } from "./MetricStrip";
import {
  closedMonthStatus,
  reportIndex,
  selectNewestDraftAfterLatestClosed,
  sortReportingMonths,
} from "./monthSelection";
import { Segmented } from "./SelectionIndicator";
import styles from "./UiV2Home.module.css";
import {
  CapitalAreaChart,
  type CapitalChartPoint,
  IncomeBarsChart,
  shortRub,
} from "./UiV2HomeCharts";
import { UiV2MonthPlate } from "./UiV2MonthPlate";
import pageStyles from "./UiV2Page.module.css";
import { UiV2Shell } from "./UiV2Shell";
import { isQueryReady, UiV2Notice, UiV2WidgetState } from "./UiV2StateBlocks";
import { accountingStartLabel, comparedToLabel } from "./uiV2Copy";
import { useHomeSelection } from "./useHomeSelection";
import {
  moneyDeltaText,
  moneyTone,
  moneyWholeDeltaText,
  moneyWholeText as whole,
  percentText,
} from "./valueFormat";

function pageGoal(goals: GoalSummary[], type: string, mode: string): GoalSummary | null {
  const candidates = goals.filter(
    (goal) => goal.goal_type === type && goal.calculation_mode === mode,
  );
  return candidates.find((goal) => goal.is_main) ?? candidates[0] ?? null;
}

function DraftPlate({ draft }: { draft: ReportingMonth }) {
  const workflowQuery = useMonthCloseWorkflow(draft.id);
  const ready = isQueryReady(workflowQuery);
  const workflow = ready ? workflowQuery.data : undefined;
  const valid =
    workflow?.contract_version === "monthly_close_workflow_v1" &&
    workflow.month.id === draft.id &&
    workflow.month.status === "draft" &&
    workflow.month.year === draft.year &&
    workflow.month.month === draft.month &&
    workflow.month.snapshot_date === draft.snapshot_date;
  const recommended =
    valid && isGuidedCloseStepId(workflow.recommended_step_id)
      ? workflow.recommended_step_id
      : null;

  return (
    <>
      <UiV2MonthPlate recommendation={recommended ? { draft, step: recommended } : undefined} />
      {workflowQuery.isError && (
        <button
          className={pageStyles.retryStep}
          type="button"
          onClick={() => void workflowQuery.refetch()}
        >
          Проверить следующий шаг
        </button>
      )}
    </>
  );
}

function capitalChartData(points: CapitalCompositionPoint[]): {
  data: CapitalChartPoint[];
  gapCount: number;
} {
  const data: CapitalChartPoint[] = [];
  let previous: CapitalCompositionPoint | undefined;
  for (const point of points) {
    if (previous && reportIndex(point) - reportIndex(previous) > 1) {
      const gapIndex = reportIndex(previous) + 1;
      const gapYear = Math.floor((gapIndex - 1) / 12);
      const gapMonth = ((gapIndex - 1) % 12) + 1;
      data.push({
        key: `gap-${gapYear}-${gapMonth}`,
        label: shortMonthLabel(gapYear, gapMonth, false),
        fullLabel: formatMonth(gapYear, gapMonth),
        amount: null,
        value: null,
      });
    }
    const amount = capitalUnavailable(point.portfolio_source_coverage)
      ? null
      : (point.liquid_capital_net?.amount ?? null);
    data.push({
      key: `${point.year}-${point.month}`,
      reportId: point.reporting_month_id,
      partial: point.portfolio_source_coverage?.status === "partial",
      label: shortMonthLabel(point.year, point.month, data.length === 0),
      fullLabel: formatMonth(point.year, point.month),
      amount,
      value: amount === null ? null : moneyToChartNumber(amount),
    });
    previous = point;
  }
  return { data, gapCount: data.filter((item) => item.key.startsWith("gap-")).length };
}

function CapitalChange({ comparison }: { comparison: ClosedReportComparison }) {
  const {
    current,
    previous,
    liquid_capital_net_delta: delta,
    liquid_capital_net_delta_pct: pct,
  } = comparison;
  if (!current || !previous || comparison.availability !== "available")
    return <>Пока нет базы сравнения</>;
  const unavailable = capitalUnavailable(comparison.liquid_capital_net_delta_coverage);
  return (
    <>
      <span className={styles.deltaChip} data-tone={unavailable ? "neutral" : moneyTone(delta)}>
        <span
          aria-describedby="v2-change-definition"
          data-testid="v2-capital-change"
          title={unavailable ? undefined : moneyDeltaText(delta)}
        >
          {unavailable ? "—" : moneyWholeDeltaText(delta, "—")}
        </span>
        {!unavailable && pct != null && (
          <span data-testid="v2-capital-change-pct">· {percentText(pct, 1, { signed: true })}</span>
        )}
      </span>
      <span id="v2-change-definition">{comparedToLabel(previous, current)}</span>
    </>
  );
}

const chartTitles = {
  capital: "Динамика капитала",
  income: "Из чего складывается доход",
  passive: "Пассивный доход по месяцам",
};

function OverviewChart({
  month,
  growth,
  comparison,
  points,
  income,
  capitalGoal,
  retryComparison,
  retryHistory,
  retryIncome,
  loadingComparison,
  loadingHistory,
  loadingIncome,
}: {
  month: ReportingMonth;
  growth: ReturnType<typeof useHomeGrowthSources>;
  comparison?: ClosedReportComparison;
  points?: CapitalCompositionPoint[];
  income?: TotalIncome;
  capitalGoal: GoalSummary | null;
  retryComparison: () => void;
  retryHistory: () => void;
  retryIncome: () => void;
  loadingComparison: boolean;
  loadingHistory: boolean;
  loadingIncome: boolean;
}) {
  const { params, update } = useHomeSelection();
  const selected = params.get("homeChart");
  const chart = selected === "passive" || selected === "income" ? selected : "capital";
  const range = params.get("homeRange");
  const span = range === "all" ? "all" : range === "3" ? 3 : 12;
  const visible = (point: { year: number; month: number }) =>
    span === "all" || reportIndex(month) - reportIndex(point) < span;
  const history = (points ?? []).filter(visible);
  const { data, gapCount } = capitalChartData(history);
  const current = comparison?.current;
  const historic = history.find(
    (p) =>
      p.reporting_month_id !== month.id && String(p.reporting_month_id) === params.get("homePoint"),
  );
  const previous = historic && points?.find((p) => reportIndex(historic) - reportIndex(p) === 1);
  const goal = capitalGoal ? moneyToChartNumber(capitalGoal.target_value.amount) : null;
  const window = income?.windows.rolling_12;
  const passive = chart === "passive";
  const receipts = (income?.points ?? []).filter(
    (p) => visible(p) && (!passive || p.passive_actual !== null),
  );
  const latest = income?.points.find(
    (p) => p.reporting_month_id === month.id && p.year === month.year && p.month === month.month,
  );
  const loading = chart === "capital" ? loadingHistory : loadingIncome;
  const title = chartTitles[chart];
  const boundary = accountingStartLabel(income?.configured_start_month ?? null);
  return (
    <MetricStrip
      label="Главные показатели"
      items={[
        {
          label: "Ликвидный капитал",
          icon: "line",
          selected: chart === "capital",
          onSelect: () => update({ homeChart: null }),
          value: current ? (
            <span data-testid="v2-capital">
              {capitalUnavailable(current.portfolio_source_coverage)
                ? "—"
                : whole(current.liquid_capital_net, "—")}
            </span>
          ) : (
            "—"
          ),
          note: comparison ? (
            <>
              <CapitalChange comparison={comparison} />
              {(current?.portfolio_source_coverage?.status === "partial" ||
                current?.portfolio_source_coverage?.source_account_financial_coverage?.status ===
                  "partial") && <span>· Частично</span>}
            </>
          ) : loadingComparison ? (
            "Загружаем…"
          ) : (
            "Нет данных"
          ),
        },
        {
          label: "Доход в месяц",
          icon: "bars",
          selected: chart === "income",
          onSelect: () => update({ homeChart: "income" }),
          value: whole(window?.monthly_average, "—"),
          note: window ? (
            <>
              Среднее за {window.months_observed} из 12 мес.
              {window.passive_share_pct !== null && (
                <span>· {percentText(window.passive_share_pct)} пассивного</span>
              )}
            </>
          ) : loadingIncome ? (
            "Загружаем…"
          ) : (
            "Нет данных"
          ),
        },
        {
          label: "Пассивный доход",
          icon: "bars",
          selected: passive,
          onSelect: () => update({ homeChart: "passive" }),
          value: window?.passive_months ? (
            <span data-testid="v2-passive-average">
              {whole(window.passive_monthly_average, "—")}
            </span>
          ) : (
            "—"
          ),
          note: window ? (
            <>
              {window.passive_months
                ? `Среднее за ${window.passive_months} из 12 мес.`
                : "Пока нет данных"}
              {latest && (
                <span>
                  · {formatMonth(month.year, month.month).split(/\s/)[0].toLocaleLowerCase("ru-RU")}{" "}
                  <span data-testid="v2-passive-actual">{whole(latest.passive_actual, "—")}</span>
                </span>
              )}
            </>
          ) : loadingIncome ? (
            "Загружаем…"
          ) : (
            "Нет данных"
          ),
        },
      ]}
    >
      <div className={styles.chart}>
        {current && chart === "capital" && (
          <PortfolioCoverageNote coverage={current.portfolio_source_coverage} month={current} />
        )}
        {!current && !loadingComparison && <UiV2WidgetState retry={retryComparison} />}
        {!income && !loadingIncome && (
          <UiV2WidgetState title="Доходы временно недоступны" retry={retryIncome} />
        )}
        <div className={styles.chartHead}>
          <h2>
            {title}
            {window && chart !== "capital" && (
              <HelpTip label="Период среднего дохода">
                Последние 12 календарных месяцев. Закрытых отчётов — {window.months_observed}, с
                пассивным доходом — {window.passive_months}
                {boundary ? ` · учёт ${boundary}` : ""}.
              </HelpTip>
            )}
          </h2>
          <Segmented aria-label="Период графика">
            {([3, 12, "all"] as const).map((value) => (
              <button
                type="button"
                key={value}
                aria-pressed={span === value}
                aria-label={value === "all" ? "Всё время" : value === 3 ? "3 месяца" : "12 месяцев"}
                onClick={() => update({ homeRange: value === 12 ? null : value, homePoint: null })}
              >
                {value === "all" ? "Всё" : `${value} мес.`}
              </button>
            ))}
          </Segmented>
        </div>
        {loading ? (
          <p className={styles.loading} role="status">
            Загружаем график…
          </p>
        ) : chart === "capital" ? (
          !points ? (
            <UiV2WidgetState retry={retryHistory} />
          ) : (
            <div
              data-testid="v2-capital-history"
              data-point-count={history.length}
              data-gap-count={gapCount}
            >
              <CapitalAreaChart
                data={data}
                selected={historic?.reporting_month_id ?? month.id}
                onSelect={(id) => update({ homePoint: id === month.id ? null : id })}
                goal={goal === null ? null : { value: goal, label: `цель ${shortRub(goal)}` }}
              />
            </div>
          )
        ) : window && receipts.length > 0 ? (
          <div
            data-testid={passive ? "v2-passive-history" : "v2-income-history"}
            data-point-count={receipts.length}
          >
            <IncomeBarsChart
              key={chart}
              points={receipts}
              passive={passive}
              average={passive ? window.passive_monthly_average : window.monthly_average}
              coverage={passive ? window.passive_months : window.months_observed}
              label={title}
            />
            {!passive && (
              <p className={styles.note}>
                В столбцах — фактические поступления.{" "}
                {window.estimate_months
                  ? `В среднем зарплата за ${window.estimate_months} мес. оценена. `
                  : ""}
                Премии в среднем распределены на год.
              </p>
            )}
          </div>
        ) : (
          income && <UiV2WidgetState title="За этот период нет данных" />
        )}
      </div>
      {chart !== "capital" ? (
        <div className={styles.strip}>
          <Link to={`/v2/income?month=${month.id}`}>
            {passive ? "Источники пассивного дохода" : "Доходы и покрытие расходов"} →
          </Link>
        </div>
      ) : historic ? (
        <HistoricalCapitalStrip
          key={historic.reporting_month_id}
          current={historic}
          previous={previous}
        />
      ) : (
        current &&
        comparison &&
        (growth ? (
          <HomeGrowthSources comparison={comparison} growth={growth} />
        ) : (
          <HomeCapitalStrip
            current={current}
            previous={comparison.previous}
            comparison={comparison}
            message={
              comparison.previous
                ? "Нет данных для разбивки."
                : "Нужны два закрытых отчёта для сравнения"
            }
          />
        ))
      )}
    </MetricStrip>
  );
}

export default function UiV2Page() {
  const monthsQuery = useQuery({
    queryKey: queryKeys.months,
    queryFn: ({ signal }) => listMonths(signal),
  });
  const months = useMemo(() => sortReportingMonths(monthsQuery.data ?? []), [monthsQuery.data]);
  const { latestClosed, newestDraft: newerDraft } = selectNewestDraftAfterLatestClosed(months);
  const closedId = latestClosed?.id ?? null;

  const comparisonQuery = useQuery({
    enabled: closedId !== null,
    queryKey: queryKeys.closedReportComparisonBasic,
    queryFn: ({ signal }) => getClosedReportComparison(signal, false),
  });
  const compositionQuery = useQuery({
    enabled: closedId !== null,
    queryKey: queryKeys.capitalComposition,
    queryFn: ({ signal }) => getCapitalComposition(signal),
  });
  const incomeQuery = useQuery(incomeTotal(closedId));
  const goalsQuery = useQuery({
    enabled: closedId !== null,
    queryKey: queryKeys.goalSummary(closedId),
    queryFn: ({ signal }) => listGoalSummary(closedId as number, {}, signal),
  });

  const monthsReady = isQueryReady(monthsQuery);
  const comparisonIdentityMatches =
    comparisonQuery.data?.comparison_basis === "latest_closed_to_previous_closed" &&
    comparisonQuery.data.current?.reporting_month_id === closedId &&
    (comparisonQuery.data.previous?.reporting_month_id ?? null) ===
      (months.filter((month) => month.status === "closed")[1]?.id ?? null);
  const comparisonReady = isQueryReady(comparisonQuery) && comparisonIdentityMatches;
  const compositionIdentityMatches =
    compositionQuery.data?.points.at(-1)?.reporting_month_id === closedId;
  const compositionReady = isQueryReady(compositionQuery) && compositionIdentityMatches;
  const income =
    isQueryReady(incomeQuery) && incomeQuery.data?.latest_closed_report_id === closedId
      ? incomeQuery.data
      : undefined;
  const goalsIdentityMatches =
    goalsQuery.data?.every(
      (goal) =>
        goal.achievement_forecast.goal_id === goal.id &&
        goal.achievement_forecast.reporting_month_id === closedId &&
        goal.achievement_forecast.method_version === "goal_achievement_v1" &&
        goal.achievement_forecast.source_forecast_version === null,
    ) ?? false;
  const goalsReady = isQueryReady(goalsQuery) && goalsIdentityMatches;
  const supportedGoals = goalsReady
    ? (goalsQuery.data ?? []).filter(
        (goal) =>
          goal.is_active &&
          goal.achievement_forecast.current_value !== null &&
          goal.achievement_forecast.progress_pct !== null &&
          (goal.goal_type !== "passive_income" ||
            (goal.achievement_forecast.passive_income_months_count ?? 0) > 0),
      )
    : [];
  const capitalGoal = pageGoal(supportedGoals, "capital", "liquid_capital_net");
  const passiveGoal = pageGoal(supportedGoals, "passive_income", "monthly_net_passive_income");
  const loading = !monthsReady;
  const mainSettled = ![comparisonQuery, compositionQuery, incomeQuery, goalsQuery].some(
    (query) => query.isPending,
  );
  const growth = useHomeGrowthSources(
    monthsReady && comparisonReady ? comparisonQuery.data : undefined,
  );

  let content: ReactNode;
  if (monthsQuery.isError) {
    content = (
      <UiV2WidgetState title="Не удалось загрузить" retry={() => void monthsQuery.refetch()} />
    );
  } else if (!monthsReady) {
    content = (
      <p className={pageStyles.loading} role="status">
        Проверяем последние закрытые отчёты…
      </p>
    );
  } else if (!latestClosed) {
    content = (
      <UiV2Notice title="Закрой первый отчёт">
        <Link to="/v2/close">Закрой первый месяц →</Link>
      </UiV2Notice>
    );
  } else {
    content = (
      <>
        <OverviewChart
          month={latestClosed}
          growth={growth}
          capitalGoal={capitalGoal}
          comparison={comparisonReady ? comparisonQuery.data : undefined}
          points={compositionReady ? compositionQuery.data?.points : undefined}
          income={income}
          retryComparison={() => void comparisonQuery.refetch()}
          retryHistory={() => void compositionQuery.refetch()}
          retryIncome={() => void incomeQuery.refetch()}
          loadingComparison={comparisonQuery.isFetching}
          loadingHistory={compositionQuery.isFetching}
          loadingIncome={incomeQuery.isFetching}
        />
        <div className={styles.grid}>
          <HomeInvestmentResults
            key={latestClosed.id}
            month={latestClosed}
            mainSettled={mainSettled}
          />
          <HomeMonth
            month={latestClosed}
            loadingIncome={incomeQuery.isFetching}
            loadingGoals={goalsQuery.isFetching}
            point={income?.points.find(
              (p) =>
                p.reporting_month_id === latestClosed.id &&
                p.year === latestClosed.year &&
                p.month === latestClosed.month,
            )}
            goals={
              goalsReady
                ? [capitalGoal, passiveGoal].filter((goal): goal is GoalSummary => !!goal)
                : null
            }
            retry={() => void goalsQuery.refetch()}
          />
        </div>
        {comparisonReady && comparisonQuery.data?.previous && comparisonQuery.data.current && (
          <CapitalGrowthHistory current={comparisonQuery.data.current} />
        )}
      </>
    );
  }

  return (
    <UiV2Shell
      active="home"
      busy={loading}
      loadMonthStatus={!monthsQuery.isPending}
      workingStatus={closedMonthStatus(months[0], monthsReady && !monthsQuery.isStale)}
      monthPlate={monthsReady && newerDraft ? <DraftPlate draft={newerDraft} /> : undefined}
      header={<ClosedReportTitle title="Обзор" month={monthsReady ? latestClosed : null} />}
    >
      {content}
    </UiV2Shell>
  );
}
