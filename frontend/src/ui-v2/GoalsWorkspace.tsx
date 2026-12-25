import {
  type MouseEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { formatApiError } from "../api/client";
import {
  createGoal,
  deleteGoal,
  type Goal,
  type GoalCreatePayload,
  type GoalSummary,
  type GoalUpdatePayload,
  listGoalSummary,
  listGoals,
  updateGoal,
} from "../api/goals";
import { listMonths } from "../api/months";
import type { ReportingMonth } from "../api/types";
import { GoalFormDialog } from "../components/GoalFormDialog";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataValue,
  EmptyState,
  ErrorState,
  Field,
  HelpTip,
  LoadingState,
  OverflowMenu,
  OverflowMenuItem,
  Panel,
  Select,
} from "../components/ui";
import { formatDate, formatMoney, formatMonth, formatPercent } from "../lib/format";
import {
  GOAL_STATUS_LABELS,
  GOAL_TYPE_LABELS,
  goalCalculationModeLabel,
  goalReasonLabel,
} from "../lib/goals";
import { rub } from "../lib/money";
import { GoalPlanBlock } from "./GoalPlanBlock";
import { IncomeTabs } from "./IncomeTabs";
import v2Styles from "./UiV2Goals.module.css";
import { UiV2Panel } from "./UiV2Panel";
import { UiV2Shell } from "./UiV2Shell";
import { UiV2Loading, UiV2Notice, UiV2WidgetState } from "./UiV2StateBlocks";
import { moneyWholeText } from "./valueFormat";

function newestMonth(rows: ReportingMonth[]): ReportingMonth | null {
  return (
    [...rows].sort((a, b) => (a.year === b.year ? b.month - a.month : b.year - a.year))[0] ?? null
  );
}

export type GoalsWorkspaceProps = {
  presentation?: "legacy" | "v2";
  /** `undefined` means no explicit v2 month was requested; `null` means invalid query context. */
  monthContext?: number | null;
  goalContext?: number | null;
  onGoalChange?: (id: number) => void;
  monthContextError?: string | null;
  incomeReturnTo?: string;
  onMonthContextChange?: (monthId: number, options?: { replace?: boolean }) => void;
};

export function GoalsWorkspace({
  presentation = "legacy",
  monthContext,
  goalContext,
  onGoalChange,
  monthContextError,
  onMonthContextChange,
}: GoalsWorkspaceProps = {}) {
  const isV2 = presentation === "v2";
  const [goals, setGoals] = useState<Goal[]>([]);
  const [summary, setSummary] = useState<GoalSummary[]>([]);
  const [months, setMonths] = useState<ReportingMonth[]>([]);
  const [selectedMonthId, setSelectedMonthId] = useState<number | null>(null);
  const [goalsLoading, setGoalsLoading] = useState(true);
  const [summaryLoading, setSummaryLoading] = useState(false);
  const [goalsError, setGoalsError] = useState<string | null>(null);
  const [summaryError, setSummaryError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editingGoal, setEditingGoal] = useState<Goal | null>(null);
  const [formBusy, setFormBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<Goal | null>(null);
  const [deleting, setDeleting] = useState(false);
  const dialogRestoreFocusRef = useRef<HTMLElement | null>(null);

  const loadGoals = useCallback(async (signal?: AbortSignal) => {
    setGoalsLoading(true);
    setGoalsError(null);
    try {
      const rows = await listGoals(true, signal);
      if (!signal?.aborted) setGoals(rows);
    } catch (error) {
      if (!signal?.aborted) {
        setGoals([]);
        setGoalsError(formatApiError(error));
      }
    } finally {
      if (!signal?.aborted) setGoalsLoading(false);
    }
  }, []);

  const loadSummary = useCallback(async (monthId: number, signal?: AbortSignal) => {
    setSummaryLoading(true);
    setSummaryError(null);
    try {
      const rows = await listGoalSummary(monthId, { includeInactive: true }, signal);
      if (!signal?.aborted) setSummary(rows);
    } catch (error) {
      if (!signal?.aborted) {
        setSummary([]);
        setSummaryError(formatApiError(error));
      }
    } finally {
      if (!signal?.aborted) setSummaryLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadGoals(controller.signal);
    void listMonths(controller.signal)
      .then((rows) => {
        if (controller.signal.aborted) return;
        setMonths(rows);
        if (isV2) {
          if (monthContext !== undefined) {
            setSelectedMonthId(monthContext);
          }
          return;
        }
        setSelectedMonthId((previous) => {
          if (previous != null && rows.some((row) => row.id === previous)) return previous;
          return newestMonth(rows)?.id ?? null;
        });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setSummaryError(formatApiError(error));
      });
    return () => controller.abort();
  }, [isV2, loadGoals, monthContext]);

  useEffect(() => {
    if (!isV2 || monthContext !== undefined) return;
    const defaultMonthId = newestMonth(months)?.id ?? null;
    if (defaultMonthId === null) return;
    setSelectedMonthId(defaultMonthId);
    onMonthContextChange?.(defaultMonthId, { replace: true });
  }, [isV2, monthContext, months, onMonthContextChange]);

  useEffect(() => {
    if (isV2 && monthContext !== undefined) setSelectedMonthId(monthContext);
  }, [isV2, monthContext]);

  const selectedMonthIdForView =
    isV2 && monthContext !== undefined ? monthContext : selectedMonthId;

  const refreshData = useCallback(async () => {
    const tasks: Promise<void>[] = [loadGoals()];
    if (selectedMonthIdForView !== null) tasks.push(loadSummary(selectedMonthIdForView));
    tasks.push(
      listMonths()
        .then(setMonths)
        .catch((error) => setSummaryError(formatApiError(error))),
    );
    await Promise.all(tasks);
  }, [loadGoals, loadSummary, selectedMonthIdForView]);

  useEffect(() => {
    if (selectedMonthIdForView == null) {
      setSummary([]);
      return;
    }
    const controller = new AbortController();
    void loadSummary(selectedMonthIdForView, controller.signal);
    return () => controller.abort();
  }, [loadSummary, selectedMonthIdForView]);

  const summaryById = useMemo(
    () =>
      new Map(
        summary
          .filter(
            (row) =>
              row.achievement_forecast.reporting_month_id === selectedMonthIdForView &&
              row.achievement_forecast.goal_id === row.id,
          )
          .map((row) => [row.id, row] as const),
      ),
    [summary, selectedMonthIdForView],
  );
  const activeGoals = useMemo(
    () =>
      goals
        .filter((goal) => goal.is_active)
        .sort((a, b) => Number(b.is_main) - Number(a.is_main) || a.id - b.id),
    [goals],
  );
  const inactiveGoals = useMemo(
    () => goals.filter((goal) => !goal.is_active).sort((a, b) => a.id - b.id),
    [goals],
  );
  const selectedMonth = months.find((row) => row.id === selectedMonthIdForView) ?? null;

  async function refresh() {
    await loadGoals();
    if (selectedMonthIdForView != null) await loadSummary(selectedMonthIdForView);
  }

  function selectMonth(monthId: number | null) {
    setSelectedMonthId(monthId);
    if (isV2 && monthId !== null) onMonthContextChange?.(monthId);
  }

  function openCreate(event: MouseEvent<HTMLButtonElement>) {
    dialogRestoreFocusRef.current = event.currentTarget;
    setEditingGoal(null);
    setFormError(null);
    setDialogOpen(true);
  }

  function openEdit(goal: Goal, trigger: HTMLButtonElement) {
    dialogRestoreFocusRef.current = trigger;
    setEditingGoal(goal);
    setFormError(null);
    setDialogOpen(true);
  }

  async function handleSubmit(payload: GoalCreatePayload | GoalUpdatePayload) {
    setFormBusy(true);
    setFormError(null);
    try {
      if (editingGoal) {
        await updateGoal(editingGoal.id, payload as GoalUpdatePayload);
      } else {
        await createGoal(payload as GoalCreatePayload);
      }
      setDialogOpen(false);
      setEditingGoal(null);
      await refresh();
    } catch (error) {
      setFormError(formatApiError(error));
    } finally {
      setFormBusy(false);
    }
  }

  async function patchGoal(goal: Goal, payload: GoalUpdatePayload) {
    setActionError(null);
    try {
      await updateGoal(goal.id, payload);
      await refresh();
    } catch (error) {
      setActionError(formatApiError(error));
    }
  }

  async function confirmDelete() {
    if (!pendingDelete) return;
    setDeleting(true);
    setActionError(null);
    try {
      await deleteGoal(pendingDelete.id);
      setPendingDelete(null);
      await refresh();
    } catch (error) {
      setPendingDelete(null);
      setActionError(formatApiError(error));
    } finally {
      setDeleting(false);
    }
  }

  const monthSelect =
    months.length > 0 ? (
      <div className={isV2 ? v2Styles.monthField : "field--inline"}>
        <Field htmlFor="goals-month" label="Оценка на месяц">
          <Select
            id="goals-month"
            onChange={(event) => {
              const value = event.target.value;
              selectMonth(value ? Number(value) : null);
            }}
            value={selectedMonthIdForView ?? ""}
          >
            {isV2 && selectedMonthIdForView === null ? (
              <option value="">Выбери отчётный месяц</option>
            ) : null}
            {isV2 &&
            selectedMonthIdForView !== null &&
            !months.some((month) => month.id === selectedMonthIdForView) ? (
              <option value={selectedMonthIdForView}>Выбранный месяц недоступен</option>
            ) : null}
            {[...months]
              .sort((a, b) => (a.year === b.year ? b.month - a.month : b.year - a.year))
              .map((month) => (
                <option key={month.id} value={month.id}>
                  {formatMonth(month.year, month.month)}
                </option>
              ))}
          </Select>
        </Field>
      </div>
    ) : null;

  const toolbar = (
    <div className={isV2 ? v2Styles.toolbar : "toolbar goals-v03__toolbar"}>
      {monthSelect}
      <Button onClick={openCreate} variant="primary">
        Создать цель
      </Button>
      <Button
        disabled={goalsLoading || summaryLoading}
        onClick={() => void refresh()}
        variant="ghost"
      >
        Обновить
      </Button>
    </div>
  );

  const monthContextNotice = selectedMonth ? (
    <p className={isV2 ? v2Styles.asOf : "goals-v03__as-of muted tiny"}>
      {isV2 ? (
        <>
          Прогресс за {formatMonth(selectedMonth.year, selectedMonth.month)} · снимок{" "}
          {formatDate(selectedMonth.snapshot_date)}.
        </>
      ) : (
        <>Прогресс на снимок {formatDate(selectedMonth.snapshot_date)}.</>
      )}
    </p>
  ) : isV2 ? (
    <UiV2Notice title="Нет доступного отчётного месяца">
      {monthContextError ??
        "Цели можно редактировать, но их финансовый прогресс пока нельзя показать."}
    </UiV2Notice>
  ) : (
    <div className="inline-alert inline-alert--warn" role="status">
      Нет отчётного месяца: цели можно редактировать, но их финансовый прогресс пока нельзя
      показать.
    </div>
  );

  const eligible = activeGoals.filter(canPlan);
  const chosen =
    goalContext === undefined
      ? (eligible.find((goal) => goal.goal_type === "capital") ?? eligible[0])
      : eligible.find((goal) => goal.id === goalContext);
  const selectedForecast = chosen && summaryById.get(chosen.id)?.achievement_forecast;
  const activeGoalCards = (
    <ul className="goal-card-grid">
      {activeGoals.map((goal) => (
        <GoalCard
          wholeRubles={isV2}
          choosePlan={isV2 ? onGoalChange : undefined}
          selected={chosen?.id === goal.id}
          goal={goal}
          key={goal.id}
          onDelete={setPendingDelete}
          onEdit={openEdit}
          onPatch={patchGoal}
          summary={summaryLoading ? undefined : summaryById.get(goal.id)}
          summaryLoading={summaryLoading}
        />
      ))}
    </ul>
  );

  let activePanelBody: ReactNode;
  if (goalsLoading) {
    activePanelBody = isV2 ? (
      <UiV2Loading label="Загружаем цели…" />
    ) : (
      <LoadingState description="Загружаем цели…" inline />
    );
  } else if (goalsError) {
    activePanelBody = isV2 ? (
      <UiV2Notice retry={() => void loadGoals()} title="Не удалось загрузить цели">
        {goalsError}
      </UiV2Notice>
    ) : (
      <div className="stack-8">
        <ErrorState description={goalsError} inline title="Не удалось загрузить цели" />
        <Button onClick={() => void loadGoals()} size="sm">
          Повторить
        </Button>
      </div>
    );
  } else if (goals.length === 0) {
    activePanelBody = isV2 ? (
      <div className={v2Styles.emptyState}>
        <UiV2WidgetState title="Целей пока нет" />
        <Button onClick={openCreate} variant="primary">
          Создать первую цель
        </Button>
      </div>
    ) : (
      <EmptyState
        action={
          <Button onClick={openCreate} size="sm" variant="primary">
            Создать цель
          </Button>
        }
        description="Список целей пока пуст."
        inline
        title="Нет целей"
      />
    );
  } else if (activeGoals.length === 0) {
    activePanelBody = isV2 ? (
      <UiV2WidgetState title="Активных целей нет. Можно создать новую или вернуть цель из архива." />
    ) : (
      <EmptyState
        description="Активных целей нет. Можно создать новую или вернуть цель из архива."
        inline
        title="Нет активных целей"
      />
    );
  } else {
    activePanelBody = activeGoalCards;
  }

  const activePanel = isV2 ? (
    <UiV2Panel
      eyebrow=""
      id="v2-goals-active-title"
      testIdPrefix="v2-goals"
      title={`Активные (${activeGoals.length})`}
      wide
    >
      {activePanelBody}
    </UiV2Panel>
  ) : (
    <Panel label="Активные" title={`Цели (${activeGoals.length})`}>
      {activePanelBody}
    </Panel>
  );

  const archive =
    !goalsLoading && !goalsError && inactiveGoals.length > 0 ? (
      <details className={`goals-archive${isV2 ? ` ${v2Styles.archive}` : ""}`}>
        <summary>
          <span>Архив</span>
          <strong>{inactiveGoals.length}</strong>
        </summary>
        <ul className="goal-card-grid goal-card-grid--archive">
          {inactiveGoals.map((goal) => (
            <GoalCard
              compact
              wholeRubles={isV2}
              goal={goal}
              key={goal.id}
              onDelete={setPendingDelete}
              onEdit={openEdit}
              onPatch={patchGoal}
              summary={summaryLoading ? undefined : summaryById.get(goal.id)}
              summaryLoading={summaryLoading}
            />
          ))}
        </ul>
      </details>
    ) : null;

  const notices = (
    <>
      {actionError ? (
        isV2 ? (
          <UiV2Notice title="Не удалось изменить цель">{actionError}</UiV2Notice>
        ) : (
          <div className="inline-alert inline-alert--error" role="alert">
            {actionError}
          </div>
        )
      ) : null}
      {summaryError ? (
        isV2 ? (
          <UiV2Notice
            retry={
              selectedMonthIdForView === null
                ? undefined
                : () => void loadSummary(selectedMonthIdForView)
            }
            title="Прогресс целей недоступен"
          >
            {summaryError}
          </UiV2Notice>
        ) : (
          <div className="inline-alert inline-alert--warn" role="status">
            Прогресс целей недоступен: {summaryError}
          </div>
        )
      ) : null}
    </>
  );

  const dialogs = (
    <>
      <GoalFormDialog
        busy={formBusy}
        error={formError}
        goal={editingGoal}
        onCancel={() => {
          if (!formBusy) {
            setDialogOpen(false);
            setEditingGoal(null);
          }
        }}
        onSubmit={handleSubmit}
        open={dialogOpen}
        restoreFocusRef={dialogRestoreFocusRef}
      />

      <ConfirmDialog
        busy={deleting}
        confirmLabel="Удалить"
        danger
        description={
          pendingDelete
            ? `Цель «${pendingDelete.name}» будет удалена безвозвратно.`
            : "Цель будет удалена."
        }
        onCancel={() => setPendingDelete(null)}
        onConfirm={() => void confirmDelete()}
        open={pendingDelete != null}
        title="Удалить цель?"
      />
    </>
  );

  if (isV2) {
    return (
      <UiV2Shell
        active="income"
        busy={goalsLoading || summaryLoading}
        onRefresh={refreshData}
        header={<h1>Доходы</h1>}
      >
        <IncomeTabs active="goals" monthId={selectedMonthIdForView} />
        <div className={v2Styles.content}>
          {toolbar}
          {monthContextNotice}
          {notices}
          {activeGoals.length > 0 && !goalsLoading && !goalsError ? activePanelBody : activePanel}
          {!goalsLoading && !goalsError && goalContext !== undefined && !chosen && (
            <UiV2WidgetState title="Для цели из ссылки план недоступен. Выбери активную цель." />
          )}
          {!goalsLoading && !summaryLoading && chosen && selectedMonth && selectedForecast && (
            <section className={v2Styles.plan} id="goal-plan" aria-labelledby="goal-plan-title">
              <h2 id="goal-plan-title">План взносов · {chosen.name}</h2>
              <GoalPlanBlock
                key={`${chosen.id}-${selectedMonth.id}-${chosen.target_value.amount}-${chosen.target_date}`}
                goal={chosen}
                monthId={selectedMonth.id}
                currentIncome={selectedForecast.current_value?.amount}
                details={<GoalDetails forecast={selectedForecast} goal={chosen} embedded />}
              />
            </section>
          )}
          {archive}
          {dialogs}
        </div>
      </UiV2Shell>
    );
  }

  return (
    <section className="goals-page goals-v03 stack-18">
      <header className="page-header">
        <p className="eyebrow">Планирование</p>
        <h1>Цели</h1>
        <p className="page-header__description">
          Текущий прогресс, оставшийся путь и одна главная цель — в одном месте.
        </p>
      </header>
      {toolbar}
      {monthContextNotice}
      {notices}
      {activePanel}
      {archive}
      {dialogs}
    </section>
  );
}

function canPlan(goal: Goal) {
  return (
    goal.is_active &&
    ((goal.goal_type === "capital" && goal.calculation_mode === "liquid_capital_net") ||
      (goal.goal_type === "passive_income" &&
        goal.calculation_mode === "monthly_net_passive_income"))
  );
}

type GoalCardProps = {
  choosePlan?: (id: number) => void;
  selected?: boolean;
  goal: Goal;
  summary: GoalSummary | undefined;
  summaryLoading: boolean;
  compact?: boolean;
  wholeRubles?: boolean;
  onEdit: (goal: Goal, trigger: HTMLButtonElement) => void;
  onDelete: (goal: Goal) => void;
  onPatch: (goal: Goal, payload: GoalUpdatePayload) => Promise<void>;
};

function GoalCard({
  goal,
  summary,
  summaryLoading,
  compact = false,
  choosePlan,
  selected,
  wholeRubles = false,
  onEdit,
  onDelete,
  onPatch,
}: GoalCardProps) {
  const forecast = summary?.achievement_forecast;
  const hasOverflowActions = !goal.is_main;
  const showPlan = !compact && !summaryLoading && forecast && canPlan(goal);

  return (
    <li
      data-selected={(choosePlan && selected) || undefined}
      className={`goal-card${goal.is_main && !wholeRubles ? " goal-card--main" : ""}${
        compact ? " goal-card--compact" : ""
      }`}
    >
      <header className="goal-card__header">
        <div className="goal-card__identity">
          <div className="goal-card__badges">
            {goal.is_main ? <Badge tone="info">Основная</Badge> : null}
            <Badge tone={goal.is_active ? "ok" : "closed"}>
              {goal.is_active ? "Активна" : "Неактивна"}
            </Badge>
          </div>
          <h3>{goal.name}</h3>
          <span className="goal-card__type">
            {GOAL_TYPE_LABELS[goal.goal_type] ?? "Другая цель"}
            {goal.target_date ? ` · срок ${formatDate(goal.target_date)}` : ""}
          </span>
        </div>

        <div className="goal-card__actions">
          <Button
            onClick={(event) => onEdit(goal, event.currentTarget)}
            size="sm"
            variant="secondary"
          >
            Изменить
          </Button>
          {hasOverflowActions ? (
            <OverflowMenu label={`Действия для цели «${goal.name}»`}>
              {goal.goal_type === "passive_income" && goal.is_active ? (
                <OverflowMenuItem onClick={() => void onPatch(goal, { is_main: true })}>
                  Сделать основной
                </OverflowMenuItem>
              ) : null}
              <OverflowMenuItem onClick={() => void onPatch(goal, { is_active: !goal.is_active })}>
                {goal.is_active ? "Деактивировать" : "Активировать"}
              </OverflowMenuItem>
              <OverflowMenuItem danger onClick={() => onDelete(goal)}>
                Удалить
              </OverflowMenuItem>
            </OverflowMenu>
          ) : null}
        </div>
      </header>

      {compact ? (
        <div className="goal-card__compact-value">
          <span>Цель</span>
          <strong title={formatMoney(goal.target_value.amount)}>
            {wholeRubles
              ? moneyWholeText(goal.target_value)
              : formatMoney(goal.target_value.amount)}
          </strong>
        </div>
      ) : (
        <GoalMetrics
          wholeRubles={wholeRubles}
          goal={goal}
          forecast={forecast}
          loading={summaryLoading}
        />
      )}

      {!compact && !showPlan ? (
        <GoalForecast forecast={forecast} goal={goal} loading={summaryLoading} />
      ) : null}

      {showPlan && choosePlan ? (
        <button
          type="button"
          className={v2Styles.choose}
          aria-pressed={selected}
          aria-controls="goal-plan"
          aria-label={`План взносов для цели «${goal.name}»`}
          onClick={() => choosePlan(goal.id)}
        >
          {selected ? "Выбрана" : "Рассчитать →"}
        </button>
      ) : showPlan ? (
        <GoalPlanBlock
          key={`${goal.id}-${forecast.reporting_month_id}-${goal.target_value.amount}-${goal.target_date}`}
          goal={goal}
          monthId={forecast.reporting_month_id}
          currentIncome={forecast.current_value?.amount}
          details={<GoalDetails forecast={forecast} goal={goal} embedded />}
        />
      ) : null}
      {!showPlan || (choosePlan && !selected) ? (
        <GoalDetails forecast={forecast} goal={goal} />
      ) : null}
    </li>
  );
}

function GoalMetrics({
  wholeRubles,
  goal,
  forecast,
  loading,
}: {
  goal: Goal;
  wholeRubles: boolean;
  forecast: GoalSummary["achievement_forecast"] | undefined;
  loading: boolean;
}) {
  const money = (amount: string) =>
    wholeRubles ? moneyWholeText(rub(amount)) : formatMoney(amount);
  const progress = !loading ? (forecast?.progress_pct ?? null) : null;
  const current = !loading ? (forecast?.current_value?.amount ?? null) : null;
  const remaining = !loading ? (forecast?.remaining_amount?.amount ?? null) : null;

  return (
    <div className="goal-card__metrics">
      <div className="goal-card__progress-row">
        <span>Прогресс</span>
        <strong>
          {loading ? "…" : progress != null ? formatPercent(progress, { digits: 1 }) : "—"}
        </strong>
      </div>
      {progress !== null ? (
        <progress
          aria-label={`Прогресс цели «${goal.name}»`}
          className="goal-card__progress"
          max={100}
          value={progress}
        />
      ) : null}
      {goal.calculation_mode === "liquid_capital_net" &&
        !loading &&
        forecast?.warnings.map((warning) => (
          <p className="muted" key={warning}>
            {warning}
          </p>
        ))}
      {wholeRubles &&
        goal.goal_type === "passive_income" &&
        forecast?.passive_income_months_count != null && (
          <span className="muted tiny">
            Среднее за {forecast.passive_income_months_count} из 12 закрытых отчётов
          </span>
        )}
      <div className="goal-card__values">
        <DataValue label="Сейчас" value={loading ? "…" : current != null ? money(current) : "—"} />
        <DataValue label="Цель" value={money(goal.target_value.amount)} />
        <DataValue
          label="Осталось"
          value={loading ? "…" : remaining != null ? money(remaining) : "—"}
        />
      </div>
    </div>
  );
}

function GoalForecast({
  forecast,
  goal,
  loading,
}: {
  forecast: GoalSummary["achievement_forecast"] | undefined;
  goal: Goal;
  loading: boolean;
}) {
  if (loading) return <span className="goal-card__forecast muted">Прогноз загружается…</span>;
  if (!forecast) return null;

  const help = forecastHelp(forecast);

  if (forecast.estimated_achievement_date) {
    return (
      <div className="goal-card__forecast">
        <span>{forecast.status === "achieved" ? "Достигнута" : "Прогноз достижения"}</span>
        <strong>{formatDate(forecast.estimated_achievement_date)}</strong>
        {help ? (
          <HelpTip label={`Подробности прогноза цели «${goal.name}»`} align="start">
            {help}
          </HelpTip>
        ) : null}
      </div>
    );
  }

  if (
    forecast.status !== "not_projectable" ||
    !["monthly_net_passive_income", "liquid_capital_net"].includes(goal.calculation_mode)
  )
    return null;

  return (
    <div className="goal-card__forecast goal-card__forecast--muted">
      <span>Прогноз даты пока недоступен</span>
      {help ? (
        <HelpTip label={`Почему нет прогноза даты для цели «${goal.name}»`} align="start">
          {help}
        </HelpTip>
      ) : null}
    </div>
  );
}

function GoalDetails({
  embedded = false,
  forecast,
  goal,
}: {
  forecast: GoalSummary["achievement_forecast"] | undefined;
  goal: Goal;
  embedded?: boolean;
}) {
  const body = (
    <div className="goal-card__details-body">
      <div>
        <span>Способ расчёта</span>
        <strong>{goalCalculationModeLabel(goal.calculation_mode)}</strong>
      </div>
      {forecast ? (
        <div>
          <span>Статус расчёта</span>
          <strong>{GOAL_STATUS_LABELS[forecast.status] ?? "Статус недоступен"}</strong>
        </div>
      ) : null}
      {forecast ? (
        <div>
          <span>Подробности оценки</span>
          <strong>{forecastHelp(forecast)}</strong>
        </div>
      ) : null}
      {goal.notes ? (
        <div>
          <span>Заметка</span>
          <strong>{goal.notes}</strong>
        </div>
      ) : null}
    </div>
  );
  return embedded ? (
    body
  ) : (
    <details className="goal-card__details">
      <summary>Подробнее</summary>
      {body}
    </details>
  );
}

function forecastHelp(forecast: GoalSummary["achievement_forecast"]): string {
  const parts: string[] = [];
  if (forecast.reason_code) parts.push(goalReasonLabel(forecast.reason_code));
  parts.push(...forecast.warnings);
  if (
    (forecast.passive_income_months_count ?? 0) > 0 ||
    forecast.passive_income_history_start_month
  ) {
    parts.push(
      forecast.passive_income_months_complete
        ? "Учтено полное окно из 12 закрытых месяцев."
        : `Учтено ${forecast.passive_income_months_count ?? 0} закрытых месяцев из 12.`,
    );
    parts.push(
      forecast.passive_income_history_start_month
        ? `Учёт с ${forecast.passive_income_history_start_month}.`
        : "Вся доступная история.",
    );
  }
  if (forecast.is_approximate) parts.push("Часть значений является оценочной.");
  if (forecast.as_of_date) parts.push(`Данные на ${formatDate(forecast.as_of_date)}.`);
  return parts.join(" ");
}
