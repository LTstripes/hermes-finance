import { datedMonthlyIncome, hasDatedInterest } from "./incomeForecast";
import { DepositEstimates } from "./DepositEstimates";
import {
  eventStatus,
  incompleteMonth,
  payoutEvidence,
  localDay,
  payoutLink,
  payoutSelection,
  payoutVersion,
  periodInfo,
  type PayoutSelection,
} from "./payoutPeriod";
import { EarlierPayments, PayoutDates, PayoutPeriodControls } from "./PayoutPeriodControls";
import { Segmented } from "./SelectionIndicator";
import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useMemo, useState, useEffect } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import { getPassiveIncomeHistory } from "../api/analytics";
import { getCashFlowLadder } from "../api/cashFlowLadder";
import { incomeMonths, incomeOverview, incomeTotal } from "./incomeQueries";
import { plannedVsActual } from "../api/plannedBudget";
import { listSavings } from "../api/savings";
import { getIncomePlanSummary } from "../api/summary";
import type {
  CashFlowLadder,
  CashFlowLadderEvent,
  CashFlowLadderMonth,
  IncomePlanSummary,
  MoneyValue,
  PassiveIncomeAverage,
  PassiveIncomeHistory,
  PassiveIncomeSelectedReport,
  PlanVsActualRow,
  ReportingMonth,
  SavingAllocation,
} from "../api/types";
import { HelpTip } from "../components/ui";
import { formatDate, formatMonth } from "../lib/format";
import { queryKeys } from "../queryClient";
import { ReportMonthSelect } from "./ReportMonthSelect";
import { ClosedReportTitle } from "./ClosedReportTitle";
import { IncomeFactBars } from "./IncomeFactBars";
import { IncomeRoutesPanel } from "./IncomeRoutes";
import { IncomeTabs } from "./IncomeTabs";
import { MonthSalaryTax } from "./MonthSalaryTax";
import { sortReportingMonths } from "./monthSelection";
import sheet from "./ReportSheet.module.css";
import { TotalIncomeSection } from "./TotalIncome";
import { AverageCard, IncomeOverview } from "./IncomeOverview";
import { CoverageCard, coverageView } from "./IncomeCoverage";
import { LifeCoverage } from "./LifeCoverage";
import incomeStyles from "./UiV2Income.module.css";
import { UiV2Shell } from "./UiV2Shell";
import { isQueryReady, UiV2Loading, UiV2Notice, UiV2WidgetState } from "./UiV2StateBlocks";
import {
  accountingStartLabel,
  eventLabel as ownerEventLabel,
  sourceLabel as ownerSourceLabel,
  PRINCIPAL_REPAYMENT_LABEL,
} from "./uiV2Copy";
import { moneyText as money } from "./valueFormat";
import { wholeMoneyText as whole } from "./wholeMoney";

type FactSelection = {
  month: ReportingMonth | null;
  valid: boolean;
};

/** Passive sources in display order, each with its asset-class colour. */
const PASSIVE_SOURCE_META = [
  ["deposit_interest", "Проценты по депозитам", "var(--c-dep)"],
  ["bond_coupons", "Купоны", "var(--c-bond)"],
  ["dividends", "Дивиденды", "var(--c-stock)"],
  ["other_capital_income", "Прочий доход от капитала", "var(--c-cash)"],
] as const;

const WEEKDAYS = ["вс", "пн", "вт", "ср", "чт", "пт", "сб"];

/** Chart window in closed reports; older reports stay one click away. */
const CHART_WINDOW = 12;

function resolveFactSelection(values: string[], closedMonths: ReportingMonth[]): FactSelection {
  if (values.length === 0) return { month: closedMonths[0] ?? null, valid: true };
  if (values.length !== 1 || !/^[1-9]\d*$/.test(values[0])) {
    return { month: null, valid: false };
  }
  const id = Number(values[0]);
  if (!Number.isSafeInteger(id)) return { month: null, valid: false };
  const month = closedMonths.find((candidate) => candidate.id === id) ?? null;
  return { month, valid: month !== null };
}

/** Geometry only: widths never feed a shown amount. */
function coordinate(value: MoneyValue | null | undefined): number | null {
  if (!value) return null;
  const number = Number(value.amount);
  return Number.isFinite(number) ? number : null;
}

function isZeroMoney(value: MoneyValue | null | undefined): boolean {
  return value != null && /^-?0(?:\.0+)?$/.test(value.amount.trim());
}

function averageDetail(average: PassiveIncomeAverage): ReactNode {
  const boundary = accountingStartLabel(average.configured_start_month);
  return (
    <HelpTip label="Период среднего дохода">
      {average.count_months} из {average.target_window_months} закрытых отчётов
      {boundary ? ` · учёт ${boundary}` : " · вся доступная история"}
    </HelpTip>
  );
}

function shortDate(value: string): { day: string; weekday: string } {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  if (!match) return { day: formatDate(value), weekday: "" };
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  return { day: `${match[3]}.${match[2]}`, weekday: WEEKDAYS[date.getUTCDay()] };
}

function Section({
  children,
  eyebrow,
  title,
  titleId,
  actions,
  testId,
  help,
}: {
  children: ReactNode;
  eyebrow?: string;
  title: string;
  titleId: string;
  actions?: ReactNode;
  testId: string;
  help?: ReactNode;
}) {
  return (
    <section aria-labelledby={titleId} className={sheet.section} data-testid={testId}>
      <div className={sheet.sectionHead}>
        <div>
          {eyebrow && <p className={sheet.eyebrow}>{eyebrow}</p>}
          <h2 id={titleId}>
            {title}
            {help}
          </h2>
        </div>
        {actions ? <div className={sheet.sectionActions}>{actions}</div> : null}
      </div>
      {children}
    </section>
  );
}

function Headlines({
  history,
  historyReady,
  selected,
  retryHistory,
}: {
  history: PassiveIncomeHistory | undefined;
  historyReady: boolean;
  selected: PassiveIncomeSelectedReport | null;
  retryHistory: () => void;
}) {
  const averageMeasured = historyReady && history !== undefined && history.average.count_months > 0;
  return (
    <section aria-label="Факт пассивного дохода" className={sheet.figures}>
      {selected ? (
        <div className={sheet.figure}>
          <span
            className={sheet.figureValue}
            data-testid="income-selected-actual"
            title={money(selected.passive_income_actual)}
          >
            {whole(selected.passive_income_actual)}
          </span>
          <span className={sheet.figureLabel}>{formatMonth(selected.year, selected.month)}</span>
        </div>
      ) : null}
      <div className={sheet.figure}>
        {historyReady && history ? (
          <>
            <span
              className={sheet.figureValue}
              data-testid="income-average"
              title={averageMeasured ? money(history.average.average) : undefined}
            >
              {averageMeasured ? whole(history.average.average) : "Недоступно"}
            </span>
            <span className={sheet.figureLabel}>
              {history.average.count_months === 0 ? "Пока нет данных · " : null}
              среднее за {history.average.count_months} из {history.average.target_window_months}{" "}
              закрытых отчётов
              {averageDetail(history.average)}
            </span>
          </>
        ) : (
          <>
            <span className={sheet.figureLabel}>Среднее за 12 мес</span>
            <UiV2WidgetState retry={retryHistory} />
          </>
        )}
      </div>
    </section>
  );
}

function SourceBreakdown({ report }: { report: PassiveIncomeSelectedReport }) {
  const parts = PASSIVE_SOURCE_META.map(([key, label, color]) => ({
    key,
    label,
    color,
    amount: report.breakdown[key],
    value: coordinate(report.breakdown[key]),
  }));
  const total = parts.reduce((sum, part) => sum + (part.value ?? 0), 0);
  // The strip only shows a split of a positive whole; otherwise the legend alone is honest.
  const drawStrip = total > 0 && parts.every((part) => part.value !== null && part.value >= 0);
  return (
    <div className={incomeStyles.breakdown}>
      <p className={incomeStyles.breakdownTitle}>
        <span>Источники · {formatMonth(report.year, report.month)}</span>
        <HelpTip label="Что входит в пассивный доход">
          Только фактический доход от капитала. Зарплата, бонусы, вознаграждения за покупки и
          возврат основной суммы сюда не входят.
        </HelpTip>
      </p>
      {drawStrip ? (
        <div aria-hidden="true" className={sheet.strip}>
          {parts
            .filter((part) => (part.value ?? 0) > 0)
            .map((part) => (
              <span
                key={part.key}
                style={{ background: part.color, flexGrow: part.value ?? 0, flexBasis: 0 }}
              />
            ))}
        </div>
      ) : null}
      <ul className={incomeStyles.sourceList}>
        {parts.map((part) => (
          <li data-zero={isZeroMoney(part.amount) || undefined} key={part.key}>
            <i aria-hidden="true" className={sheet.dot} style={{ background: part.color }} />
            <span>{part.label}</span>
            <strong className={sheet.amount} title={money(part.amount)}>
              {whole(part.amount)}
            </strong>
          </li>
        ))}
        <li className={incomeStyles.sourceTotal}>
          <i aria-hidden="true" />
          <span>Всего чистого пассивного дохода</span>
          <strong className={sheet.amount} title={money(report.passive_income_actual)}>
            {whole(report.passive_income_actual)}
          </strong>
        </li>
      </ul>
    </div>
  );
}

function PassiveSection({
  history,
  historyReady,
  factHistory,
  factReady,
  factLoading,
  goal,
  selectedMonth,
  closedMonths,
  selectionValid,
  onSelect,
  retryHistory,
  retryFact,
}: {
  history: PassiveIncomeHistory | undefined;
  historyReady: boolean;
  factHistory: PassiveIncomeHistory | undefined;
  factReady: boolean;
  factLoading: boolean;
  goal: MoneyValue | null;
  selectedMonth: ReportingMonth | null;
  closedMonths: ReportingMonth[];
  selectionValid: boolean;
  onSelect: (monthId: number) => void;
  retryHistory: () => void;
  retryFact: () => void;
}) {
  const [showAll, setShowAll] = useState(false);
  const points = history?.points ?? [];
  const selectedIndex = points.findIndex((point) => point.reporting_month_id === selectedMonth?.id);
  // A selected month older than the window keeps the whole history in view.
  const selectedOlder = selectedIndex !== -1 && selectedIndex < points.length - CHART_WINDOW;
  const windowed = points.length > CHART_WINDOW && !showAll && !selectedOlder;
  const visible = windowed ? points.slice(-CHART_WINDOW) : points;
  const selected = factReady ? (factHistory?.selected_report ?? null) : null;
  const averageMeasured = historyReady && history !== undefined && history.average.count_months > 0;
  return (
    <Section
      actions={
        <>
          {points.length > CHART_WINDOW ? (
            <Segmented aria-label="Период графика">
              <button
                aria-pressed={windowed}
                disabled={selectedOlder}
                onClick={() => setShowAll(false)}
                type="button"
              >
                12 мес
              </button>
              <button aria-pressed={!windowed} onClick={() => setShowAll(true)} type="button">
                Всё
              </button>
            </Segmented>
          ) : null}
          <ReportMonthSelect
            label="Месяц"
            aria-label="Отчёт для разбивки фактического дохода"
            onChange={(event) => onSelect(Number(event.target.value))}
            value={selectedMonth ? String(selectedMonth.id) : ""}
          >
            {!selectionValid ? <option value="">Выбери закрытый отчёт</option> : null}
            {closedMonths.map((month) => (
              <option key={month.id} value={month.id}>
                {formatMonth(month.year, month.month)}
              </option>
            ))}
          </ReportMonthSelect>
        </>
      }
      eyebrow="Получено · факт закрытых отчётов"
      testId="income-history-panel"
      title="Пассивный доход"
      titleId="income-history-title"
    >
      <Headlines
        history={history}
        historyReady={historyReady}
        retryHistory={retryHistory}
        selected={selected}
      />
      {!historyReady ? null : points.length === 0 ? (
        <UiV2WidgetState title="История появится после закрытия первого отчёта" />
      ) : (
        <div className={incomeStyles.factLayout}>
          <IncomeFactBars
            average={averageMeasured ? (history?.average.average ?? null) : null}
            goal={goal}
            onSelect={onSelect}
            points={visible}
            selectedId={selectionValid ? (selectedMonth?.id ?? null) : null}
          />
          {!selectionValid ? (
            <UiV2WidgetState title="Выбери только закрытый отчёт для фактической разбивки" />
          ) : factLoading ? (
            <UiV2Loading label="Загружаем источники дохода…" />
          ) : !factReady ? (
            <UiV2WidgetState retry={retryFact} />
          ) : selected ? (
            <SourceBreakdown report={selected} />
          ) : (
            <UiV2WidgetState title="История появится после закрытия первого отчёта" />
          )}
        </div>
      )}
      {selectionValid && selected && selectedMonth && (
        <IncomeRoutesPanel monthId={selectedMonth.id} />
      )}
    </Section>
  );
}

function EventRow({ event, showSource }: { event: CashFlowLadderEvent; showSource: boolean }) {
  const principal = event.component === "redemption_principal";
  const date = shortDate(event.expected_date);
  return (
    <li
      className={incomeStyles.event}
      data-component={event.component}
      data-testid={`income-event-${event.source_kind}-${event.source_id}`}
    >
      <span className={incomeStyles.eventWhen}>
        <time dateTime={event.expected_date}>
          {date.day}
          <small>{date.weekday}</small>
        </time>
        <span className={incomeStyles.tag} data-component={event.component}>
          {principal ? (
            <abbr title={PRINCIPAL_REPAYMENT_LABEL}>Погашение</abbr>
          ) : (
            ownerEventLabel(event.component)
          )}
        </span>
      </span>
      <span className={incomeStyles.eventWhat}>
        <strong>
          {event.short_name === undefined
            ? (event.instrument_name ?? "Без инструмента")
            : (event.short_name ??
              (event.instrument_id == null ? "Без инструмента" : "Без названия"))}
        </strong>
        <small className={incomeStyles.eventAccount}>
          {event.account_name}
          {showSource ? ` · ${ownerSourceLabel(event.source_kind)}` : ""}
        </small>
        <small
          className={incomeStyles.eventAccount}
          title={
            event.source_as_of_date
              ? `Источник от ${formatDate(event.source_as_of_date)}`
              : undefined
          }
        >
          {eventStatus(event, localDay())}
        </small>
      </span>
      <strong
        className={incomeStyles.eventAmount}
        data-principal={principal || undefined}
        title={money(event.expected_net_amount)}
      >
        {event.is_approximate ? (
          <abbr className={incomeStyles.approx} title="оценка">
            ≈{" "}
          </abbr>
        ) : null}
        {whole(event.expected_net_amount)}
        {principal ? " · не доход" : ""}
      </strong>
    </li>
  );
}

function sourceLabels(events: CashFlowLadderEvent[]): string[] {
  return Array.from(new Set(events.map((event) => ownerSourceLabel(event.source_kind))));
}

function EventList({ events }: { events: CashFlowLadderEvent[] }) {
  if (events.length === 0) {
    return <p className={sheet.muted}>Нет известных событий в этом окне.</p>;
  }
  const mixedSources = sourceLabels(events).length > 1;
  return (
    <ul className={incomeStyles.timeline}>
      {events.map((event) => (
        <EventRow
          event={event}
          showSource={mixedSources}
          key={`${event.source_kind}-${event.source_id}-${event.expected_date}`}
        />
      ))}
    </ul>
  );
}

function WindowSummary({
  ladder,
  selection,
}: {
  ladder: CashFlowLadder;
  selection: PayoutSelection;
}) {
  const { items, income, principal, window, missingIncome, incomplete } = periodInfo(
    ladder,
    selection.range,
  );
  const dated = window?.passive_income ?? ladder.period?.passive_income;
  return (
    <div className={incomeStyles.windowSummary} data-testid={`income-window-${selection.range}`}>
      <PayoutDates selection={selection} ladder={ladder} />
      <p className={incomeStyles.windowTotals}>
        <span>
          {missingIncome && income
            ? "Только оценка процентов по вкладам"
            : window
              ? "Прогноз дохода"
              : "Доход по датам"}{" "}
          <strong title={money(income)}>{income ? `≈ ${whole(income)}` : "—"}</strong>
        </span>
        {window &&
          !missingIncome &&
          window.deposit_interest_estimate &&
          !isZeroMoney(window.deposit_interest_estimate) && (
            <span>
              {whole(dated)} по датам + ≈ {whole(window.deposit_interest_estimate)} по вкладам
            </span>
          )}
        {!window &&
        ladder.period &&
        ladder.forecast?.totals.deposit_estimate !== null &&
        ladder.upcoming_30_days.deposit_estimates?.length ? (
          <span>Вклады отдельно · ≈ {whole(ladder.period.deposit_interest)}</span>
        ) : null}
        {(incomplete || (principal && !isZeroMoney(principal))) && (
          <span>
            Возврат номинала ·{" "}
            <strong data-principal title={money(principal)}>
              {principal ? whole(principal) : "—"}
            </strong>
          </span>
        )}
        {items.length > 5 && <span>Первые 5 из {items.length}</span>}
      </p>
      <EventList events={items.slice(0, 5)} />
      {window && <DepositEstimates upcoming={window} />}
      <EarlierPayments ladder={ladder} today={selection.today} />
    </div>
  );
}

function LadderMonth({
  month,
  max,
  estimates,
  incomplete,
}: {
  month: CashFlowLadderMonth;
  max: number;
  estimates: boolean;
  incomplete: boolean;
}) {
  const withInterest = hasDatedInterest(month);
  const value = coordinate(month.passive_income) ?? 0;
  const width = max > 0 ? `${(Math.max(0, value) / max) * 100}%` : "0%";
  const row = (
    <>
      <span className={incomeStyles.monthName}>{formatMonth(month.year, month.month)}</span>
      <span aria-hidden="true" className={incomeStyles.monthTrack}>
        <span style={{ width }} />
      </span>
      <strong className={`${sheet.amount} ${incomeStyles.monthAmount}`}>
        {month.is_approximate ? (
          <abbr className={incomeStyles.approx} title="оценка">
            ≈{" "}
          </abbr>
        ) : null}
        {payoutEvidence(month.items, incomplete).income || estimates
          ? money(month.passive_income)
          : "—"}
        {withInterest && <small> · прогноз</small>}
      </strong>
      <span className={incomeStyles.monthPrincipal}>
        {isZeroMoney(month.redemption_principal)
          ? null
          : `+ ${money(month.redemption_principal)} возврат`}
      </span>
    </>
  );
  if (month.items.length === 0) {
    return <li className={incomeStyles.monthRow}>{row}</li>;
  }
  return (
    <li>
      <details className={incomeStyles.monthDetails}>
        <summary className={incomeStyles.monthRow}>{row}</summary>
        <div className={incomeStyles.monthBody}>
          <p className={sheet.muted}>
            Прогноз с погашениями · {money(month.total_cash_flow)}
            {isZeroMoney(month.redemption_principal)
              ? ""
              : ` · ${PRINCIPAL_REPAYMENT_LABEL.toLowerCase()} ${money(month.redemption_principal)} не доход`}
          </p>
          {withInterest && (
            <p className={sheet.muted}>
              Доход по датам · {money(datedMonthlyIncome(month))}. Проценты с датой заменяют оценку
              по тому же счёту за этот месяц.
            </p>
          )}
          <EventList events={month.items} />
        </div>
      </details>
    </li>
  );
}

function LadderSection({
  calendar,
  selection,
  ladder,
  loading,
  retry,
}: {
  calendar: string;
  selection: PayoutSelection;
  ladder: CashFlowLadder | undefined;
  loading: boolean;
  retry: () => void;
}) {
  const monthMax = Math.max(
    0,
    ...(ladder?.months.map((month) => coordinate(month.passive_income) ?? 0) ?? []),
  );
  return (
    <Section
      actions={<Link to={calendar}>Все выплаты →</Link>}
      testId="income-ladder-panel"
      title={selection.historical || selection.report ? "План выплат" : "Ближайшие выплаты"}
      titleId="income-ladder-title"
    >
      <PayoutPeriodControls selection={selection} income />
      {loading ? (
        <UiV2Loading label="Загружаем ближайшие выплаты…" />
      ) : !ladder ? (
        <UiV2WidgetState retry={retry} />
      ) : (
        <>
          <div id="income-ladder-content">
            <WindowSummary ladder={ladder} selection={selection} />
            {selection.range === 12 && (
              <details className={incomeStyles.earlier}>
                <summary>Прогноз по месяцам</summary>
                {!!ladder.period?.final_month_items.length && (
                  <p className={sheet.muted}>
                    Оценка по вкладам рассчитана на 12 месяцев. Выплаты за часть следующего месяца
                    входят в итог по датам и видны в календаре.
                  </p>
                )}
                <ul aria-label="Выплаты по месяцам" className={incomeStyles.monthList}>
                  {ladder.months.map((month) => (
                    <LadderMonth
                      key={`${month.year}-${month.month}`}
                      max={monthMax}
                      month={month}
                      incomplete={incompleteMonth(
                        ladder,
                        `${month.year}-${String(month.month).padStart(2, "0")}`,
                      )}
                      estimates={
                        ladder.forecast
                          ? ladder.forecast.months.find(
                              (row) =>
                                row.month ===
                                `${month.year}-${String(month.month).padStart(2, "0")}`,
                            )?.income != null
                          : !!ladder.upcoming_30_days.deposit_estimates?.length
                      }
                    />
                  ))}
                </ul>
              </details>
            )}
          </div>
          {ladder.warnings.length > 0 ? (
            <ul className={incomeStyles.warningList}>
              {ladder.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          ) : null}
        </>
      )}
    </Section>
  );
}

function PlanTable({ rows }: { rows: PlanVsActualRow[] }) {
  const visible = rows.filter((row) => row.planned !== null || row.actual !== null);
  const max = Math.max(
    0,
    ...visible.flatMap((row) => [coordinate(row.planned) ?? 0, coordinate(row.actual) ?? 0]),
  );
  const groups = [
    { title: "Обязательные", rows: visible.filter((row) => row.expense_type === "mandatory") },
    { title: "Остальные", rows: visible.filter((row) => row.expense_type !== "mandatory") },
  ].filter((group) => group.rows.length > 0);
  const share = (value: MoneyValue | null) => {
    const number = coordinate(value);
    return number === null || max <= 0 ? null : `${(Math.max(0, number) / max) * 100}%`;
  };
  return (
    <table className={incomeStyles.planTable}>
      <caption className={sheet.visuallyHidden}>План и факт расходов</caption>
      <thead>
        <tr>
          <th scope="col">Статья</th>
          <td />
          <th scope="col">Факт</th>
          <th scope="col">План</th>
        </tr>
      </thead>
      {groups.map((group) => (
        <tbody key={group.title}>
          {groups.length > 1 ? (
            <tr className={incomeStyles.planGroup}>
              <th colSpan={4} scope="colgroup">
                {group.title}
              </th>
            </tr>
          ) : null}
          {group.rows.map((row) => {
            const actual = share(row.actual);
            const planned = share(row.planned);
            return (
              <tr key={`${row.expense_type}-${row.category}`}>
                <th scope="row">{row.category}</th>
                <td aria-hidden="true" className={incomeStyles.planBarCell}>
                  <span className={incomeStyles.planBar}>
                    {actual ? (
                      <span className={incomeStyles.planFact} style={{ width: actual }} />
                    ) : null}
                    {planned ? (
                      <span className={incomeStyles.planMark} style={{ left: planned }} />
                    ) : null}
                  </span>
                </td>
                <td className={sheet.amount}>{row.actual ? money(row.actual) : "—"}</td>
                <td className={`${sheet.amount} ${incomeStyles.planCell}`}>
                  {row.planned ? money(row.planned) : "—"}
                </td>
              </tr>
            );
          })}
        </tbody>
      ))}
    </table>
  );
}

function PlanSection({
  budget,
  budgetReady,
  savings,
  savingsReady,
  savingTotal,
  retryBudget,
  retrySavings,
  monthId,
}: {
  budget: PlanVsActualRow[];
  budgetReady: boolean;
  savings: SavingAllocation[];
  savingsReady: boolean;
  savingTotal: IncomePlanSummary["cash_balance"] | undefined;
  retryBudget: () => void;
  retrySavings: () => void;
  monthId: number;
}) {
  return (
    <Section
      eyebrow="План · последний закрытый отчёт"
      testId="income-plan-panel"
      title="Расходы и накопления"
      titleId="income-plan-title"
    >
      <div className={incomeStyles.planBlock}>
        {!budgetReady ? (
          <UiV2WidgetState retry={retryBudget} />
        ) : !budget.some((row) => row.planned !== null) ? (
          <Link to={`/v2/close?month=${monthId}&panel=budget`}>Статьи расходов — в месяце</Link>
        ) : (
          <PlanTable rows={budget} />
        )}
      </div>
      {savingsReady &&
      savings.every((row) => isZeroMoney(row.amount)) &&
      isZeroMoney(savingTotal?.breakdown.saving_allocations) ? null : (
        <div className={incomeStyles.planBlock}>
          <h3>Накопления</h3>
          {!savingsReady ? (
            <UiV2WidgetState retry={retrySavings} />
          ) : savings.length === 0 ? (
            <p className={sheet.muted}>Накопления не заданы.</p>
          ) : (
            <ul className={incomeStyles.savingList}>
              {savings.map((saving) => (
                <li key={saving.id}>
                  <span>{saving.destination}</span>
                  <strong className={sheet.amount}>{money(saving.amount)}</strong>
                </li>
              ))}
              {savingTotal?.breakdown.saving_allocations ? (
                <li className={incomeStyles.savingTotal}>
                  <span>Всего за месяц</span>
                  <strong className={sheet.amount}>
                    {money(savingTotal.breakdown.saving_allocations)}
                  </strong>
                </li>
              ) : null}
            </ul>
          )}
        </div>
      )}
    </Section>
  );
}

export default function UiV2IncomePage() {
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const [analyticsOpen, setAnalyticsOpen] = useState(false);
  const monthsQuery = useQuery(incomeMonths);
  const months = useMemo(() => sortReportingMonths(monthsQuery.data ?? []), [monthsQuery.data]);
  const latestClosed = months.find((month) => month.status === "closed") ?? null;
  const closedMonths = useMemo(() => months.filter((month) => month.status === "closed"), [months]);
  const planningId = latestClosed?.id ?? null;
  const factSelection = resolveFactSelection(params.getAll("month"), closedMonths);
  const factId = factSelection.month?.id ?? null;

  const historical = params.get("forecast") === "history" || payoutVersion(params) !== "v1";
  const payoutMonth = historical ? factSelection.month : latestClosed;
  const selection = payoutSelection(params, payoutMonth, historical, 30);
  const calendar = payoutMonth
    ? payoutLink("/v2/data/payouts", payoutMonth.id, selection)
    : undefined;
  const overview = useQuery(
    incomeOverview(planningId, payoutSelection(params, latestClosed, historical, 30).from),
  );
  const total = useQuery(incomeTotal(planningId));
  const income =
    isQueryReady(total) && total.data?.latest_closed_report_id === planningId
      ? total.data
      : undefined;
  // Recover each panel independently when one calculation prevents the combined response.
  const summaryFallback = useQuery({
    enabled: planningId !== null && overview.isError,
    queryKey: queryKeys.incomePlanSummary(planningId),
    queryFn: ({ signal }) => getIncomePlanSummary(planningId as number, signal, true),
  });
  const headlineHistoryQuery = useQuery({
    enabled: planningId !== null,
    queryKey: queryKeys.passiveIncomeHistory(planningId),
    queryFn: ({ signal }) => getPassiveIncomeHistory(planningId as number, signal),
  });
  const factHistoryQuery = useQuery({
    enabled: factId !== null,
    queryKey: queryKeys.passiveIncomeHistory(factId),
    queryFn: ({ signal }) => getPassiveIncomeHistory(factId as number, signal),
  });
  const ladderFallback = useQuery({
    enabled: !!payoutMonth && (historical || overview.isError),
    queryKey: [
      ...queryKeys.cashFlowLadder(payoutMonth?.id ?? null),
      !historical,
      selection.from,
      selection.version,
    ],
    queryFn: ({ signal }) =>
      getCashFlowLadder(
        payoutMonth?.id as number,
        signal,
        !historical,
        selection.from,
        selection.version,
      ),
  });
  const budgetQuery = useQuery({
    enabled: planningId !== null,
    queryKey: queryKeys.planVsActual(planningId),
    queryFn: ({ signal }) => plannedVsActual(planningId as number, signal),
  });
  const savingsQuery = useQuery({
    enabled: planningId !== null,
    queryKey: queryKeys.savings(planningId),
    queryFn: ({ signal }) => listSavings(planningId as number, signal),
  });

  const summaryQuery = overview.isError ? summaryFallback : overview;
  const ladderQuery = historical || overview.isError ? ladderFallback : overview;
  const summaryData = overview.isError ? summaryFallback.data : overview.data?.summary;
  const ladder = historical || overview.isError ? ladderFallback.data : overview.data?.ladder;
  const monthsReady = isQueryReady(monthsQuery);
  const summaryReady =
    planningId !== null &&
    isQueryReady(summaryQuery) &&
    summaryData?.month.id === planningId &&
    summaryData.month.status === "closed" &&
    summaryData.forecast_version === "v1";
  const coverageReady =
    summaryReady &&
    summaryData?.coverage !== undefined &&
    summaryData.month.snapshot_date === latestClosed?.snapshot_date &&
    summaryData.month.year === latestClosed.year &&
    summaryData.month.month === latestClosed.month;
  const headlineHistoryReady =
    planningId !== null &&
    isQueryReady(headlineHistoryQuery) &&
    headlineHistoryQuery.data?.latest_closed_report_id === planningId;
  const factHistoryReady =
    factId !== null &&
    isQueryReady(factHistoryQuery) &&
    factHistoryQuery.data?.latest_closed_report_id === planningId &&
    factHistoryQuery.data.selected_report?.reporting_month_id === factId;
  const ladderReady =
    planningId !== null &&
    isQueryReady(ladderQuery) &&
    ladder?.forecast_version === selection.version &&
    ladder.as_of_date === payoutMonth?.snapshot_date &&
    (!ladder.period || ladder.period.from_date === selection.from);
  const budgetReady = isQueryReady(budgetQuery);
  const savingsReady =
    isQueryReady(savingsQuery) &&
    (savingsQuery.data?.every((row) => row.reporting_month_id === planningId) ?? false);

  const selectFactMonth = (monthId: number) => {
    const next = new URLSearchParams(params);
    if (latestClosed?.id === monthId) next.delete("month");
    else next.set("month", String(monthId));
    setParams(next, { replace: true });
  };

  const historyLoading = headlineHistoryQuery.isFetching;
  const coverageLoading = summaryQuery.isFetching || historyLoading;
  useEffect(() => {
    if (location.hash === "#income-history-title" && monthsReady && !historyLoading) {
      const title = document.getElementById("income-history-title");
      title?.scrollIntoView?.({ block: "start" });
    }
  }, [location, monthsReady, historyLoading]);

  let content: ReactNode;
  if (monthsQuery.isError) {
    content = (
      <UiV2WidgetState title="Не удалось загрузить" retry={() => void monthsQuery.refetch()} />
    );
  } else if (!monthsReady) {
    content = <UiV2Loading label="Проверяем последний закрытый отчёт…" />;
  } else if (!latestClosed) {
    content = (
      <UiV2Notice title="Закрой первый отчёт">
        <Link to="/v2/close">Закрой первый месяц →</Link>
      </UiV2Notice>
    );
  } else {
    const summary = summaryReady ? summaryData : undefined;
    const comparison =
      coverageReady && summary
        ? coverageView(
            summary,
            headlineHistoryReady ? headlineHistoryQuery.data : undefined,
            budgetReady ? budgetQuery.data : undefined,
            income,
          )
        : undefined;
    const goal = summary?.coverage.goal_target ?? null;
    content = (
      <div className={sheet.sheet}>
        <IncomeOverview
          key={latestClosed.id}
          selection={selection}
          calendar={calendar}
          month={latestClosed}
          data={income}
          comparison={comparison}
          ladder={ladderReady ? ladder : undefined}
          loading={total.isFetching}
          coverageLoading={coverageLoading}
          ladderLoading={ladderQuery.isFetching}
          retry={() => void total.refetch()}
        />
        <LifeCoverage key={`life-${latestClosed.id}`} monthId={latestClosed.id} />
        <div className={incomeStyles.columns}>
          {calendar ? (
            <LadderSection
              calendar={calendar}
              selection={selection}
              ladder={ladderReady ? ladder : undefined}
              loading={ladderQuery.isFetching}
              retry={() => void ladderQuery.refetch()}
            />
          ) : (
            <UiV2Notice title="Прогноз недоступен">
              Выбери закрытый отчёт для исторического прогноза.
            </UiV2Notice>
          )}
          <div className={sheet.sheet}>
            {income && <AverageCard window={income.windows.rolling_12} />}
            {coverageLoading ? (
              <UiV2Loading label="Проверяем покрытие расходов…" />
            ) : comparison ? (
              <CoverageCard view={comparison} />
            ) : (
              <UiV2WidgetState
                title="Покрытие расходов временно недоступно"
                retry={() => void summaryQuery.refetch()}
              />
            )}
          </div>
        </div>
        {income && (
          <details
            className={incomeStyles.analytics}
            open={analyticsOpen}
            onToggle={(event) => setAnalyticsOpen(event.currentTarget.open)}
          >
            <summary>Как рассчитан средний доход · итоги за год и всю историю</summary>
            {analyticsOpen && <TotalIncomeSection data={income} />}
          </details>
        )}
        {factSelection.valid && factSelection.month && (
          <MonthSalaryTax
            view="report"
            monthId={factSelection.month.id}
            title={`Зарплата · ${formatMonth(factSelection.month.year, factSelection.month.month)}`}
          />
        )}
        {historyLoading ? (
          <UiV2Loading label="Загружаем пассивный доход…" />
        ) : (
          <PassiveSection
            closedMonths={closedMonths}
            factHistory={factHistoryReady ? factHistoryQuery.data : undefined}
            factReady={factHistoryReady}
            factLoading={factHistoryQuery.isFetching}
            goal={goal && !isZeroMoney(goal) ? goal : null}
            history={headlineHistoryReady ? headlineHistoryQuery.data : undefined}
            historyReady={headlineHistoryReady}
            onSelect={selectFactMonth}
            retryFact={() => void factHistoryQuery.refetch()}
            retryHistory={() => void headlineHistoryQuery.refetch()}
            selectedMonth={factSelection.month}
            selectionValid={factSelection.valid}
          />
        )}
        {budgetQuery.isFetching || savingsQuery.isFetching ? (
          <UiV2Loading label="Загружаем план и накопления…" />
        ) : (
          <PlanSection
            monthId={planningId as number}
            budget={budgetReady ? (budgetQuery.data ?? []) : []}
            budgetReady={budgetReady}
            retryBudget={() => void budgetQuery.refetch()}
            retrySavings={() => void savingsQuery.refetch()}
            savingTotal={summary?.cash_balance}
            savings={savingsReady ? (savingsQuery.data ?? []) : []}
            savingsReady={savingsReady}
          />
        )}
      </div>
    );
  }

  return (
    <UiV2Shell
      active="income"
      busy={!monthsReady}
      header={
        <ClosedReportTitle
          links={
            latestClosed ? (
              <Link to={`/v2/close?month=${latestClosed.id}`}>Данные отчётного месяца →</Link>
            ) : null
          }
          month={monthsReady ? latestClosed : null}
          title="Доходы"
        />
      }
    >
      <IncomeTabs active="overview" monthId={factId ?? planningId} payoutLink={calendar} />
      {content}
    </UiV2Shell>
  );
}
