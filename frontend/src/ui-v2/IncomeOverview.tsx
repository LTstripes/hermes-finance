import { useState } from "react";
import { Link } from "react-router";
import type { TotalIncome, TotalIncomeWindow } from "../api/totalIncome";
import type { CashFlowLadder, ReportingMonth } from "../api/types";
import {
  Amount,
  CoverageNotes,
  type CoverageView,
  expenseBase,
  monthlyShare,
  pct,
  Row,
} from "./IncomeCoverage";
import { formatMonth, shortMonthLabel } from "../lib/format";
import {
  datedMonthlyIncome,
  hasDatedInterest,
  hasDepositSnapshots,
  noDepositSnapshots,
  interestNote,
} from "./incomeForecast";
import { toKopecks } from "../lib/money";
import { IncomeColumns, type IncomeColumn } from "./IncomeColumns";
import { type PayoutSelection, incompleteMonth, payoutEvidence, periodInfo } from "./payoutPeriod";
import { MetricStrip } from "./MetricStrip";
import { Segmented } from "./SelectionIndicator";
import { UiV2Loading, UiV2WidgetState } from "./UiV2StateBlocks";
import { moneyText } from "./valueFormat";
import { wholeMoneyText as whole } from "./wholeMoney";
import sheet from "./ReportSheet.module.css";
import styles from "./UiV2Income.module.css";

const titles = {
  income: "Состав дохода",
  coverage: "Что покрывает пассивный доход",
  forecast: "Ожидаемые выплаты",
};
const ranges = [
  [3, "3 мес."],
  [12, "12 мес."],
  [0, "Всё"],
] as const;
const incomeLayers = [
  ["Зарплата", "var(--c-bond)"],
  ["Премия", "var(--c-dep)"],
  ["Пассивный доход", "var(--pos)"],
] as const;

export function AverageCard({ window }: { window: TotalIncomeWindow }) {
  return (
    <section className={sheet.section} aria-label="В среднем за месяц">
      <h2>В среднем за месяц</h2>
      <div>
        <Row
          title="Зарплата"
          note={window.estimate_months ? `С оценкой за ${window.estimate_months} мес.` : undefined}
        >
          <Amount value={window.salary_monthly_average} />
        </Row>
        <Row title="Премия" note="В пересчёте на месяц">
          <Amount value={window.bonus_smoothed_monthly} />
        </Row>
        <Row
          title={<a href="#income-history-title">Пассивный доход →</a>}
          note={[
            window.passive_share_pct != null ? `${pct(window.passive_share_pct)} дохода` : null,
            `${window.passive_months} из 12 мес.`,
          ]
            .filter(Boolean)
            .join(" · ")}
        >
          <Amount value={window.passive_months ? window.passive_monthly_average : null} />
        </Row>
      </div>
    </section>
  );
}

function historyColumns(
  data: TotalIncome | undefined,
  months: number,
  comparison?: CoverageView,
): IncomeColumn[] {
  const points = data?.points ?? [];
  const end = points.at(-1);
  const latest = end ? end.year * 12 + end.month : 0;
  return points
    .filter((p) => !months || latest - (p.year * 12 + p.month) < months)
    .map((p) => {
      const label = formatMonth(p.year, p.month);
      const item = {
        key: String(p.reporting_month_id),
        label,
        tick: shortMonthLabel(p.year, p.month, false),
      };
      const more = (
        <Link
          key={p.reporting_month_id}
          to={`/v2/income?month=${p.reporting_month_id}#income-history-title`}
        >
          Источники за месяц →
        </Link>
      );
      if (comparison) {
        const {
          summary: { coverage, month },
          actualPct,
          forecastPct,
          period,
        } = comparison;
        const expense = expenseBase(coverage);
        const amount = p.passive_actual;
        const share = monthlyShare(amount, expense);
        const content = (
          <>
            <b>{label}</b>
            <strong>
              За месяц · {pct(share)} · {moneyText(amount, "нет данных")}
            </strong>
            <div>
              В среднем · {pct(actualPct)}
              {period && ` · ${period}`}
            </div>
            <div>Прогноз · {pct(forecastPct)}</div>
            <div>
              Расходы · {formatMonth(month.year, month.month)} · {moneyText(expense)}
            </div>
          </>
        );
        return {
          ...item,
          values: [share],
          content,
          detail: (
            <>
              {content}
              {more}
            </>
          ),
        };
      }
      const content = (
        <>
          <b>{label} · факт</b>
          <strong>{moneyText(p.total_actual, "Данные неполные")}</strong>
          <dl className={styles.incomeParts}>
            <dt>Зарплата</dt>
            <dd>{moneyText(p.salary_actual, "нет данных")}</dd>
            <dt>Премия</dt>
            <dd>{moneyText(p.bonus_net)}</dd>
            <dt>Пассивный доход</dt>
            <dd>{moneyText(p.passive_actual, "нет данных")}</dd>
          </dl>
        </>
      );
      return {
        ...item,
        values: [
          p.salary_actual?.amount ?? null,
          p.bonus_net.amount,
          p.passive_actual?.amount ?? null,
        ],
        content,
        detail: (
          <>
            {content}
            <p>Прочие поступления отдельно · {moneyText(p.other_net)}</p>
            {more}
          </>
        ),
      };
    });
}

function payoutMonthLink(calendar: string, month: string) {
  const [path, query] = calendar.split("?");
  const params = new URLSearchParams(query);
  params.set("payoutMonth", month);
  params.set("payoutRange", "12");
  return `${path}?${params}`;
}

function forecastNote(
  period: ReturnType<typeof periodInfo> | undefined,
  snapshot: string | undefined,
  loading: boolean,
) {
  if (!period) return loading ? "Загружаем выплаты…" : "Нет данных";
  if (period.annual?.status === "confirmed_empty") return "Выплат по графику нет";
  if (period.annual && period.incomplete && period.income)
    return "Известная часть · график неполный";
  if (period.missingIncome)
    return period.income ? "Только оценка процентов по вкладам" : "Нет подтверждённого прогноза";
  const upcoming = period.window;
  if (!upcoming) return "Без возврата капитала и оценок по вкладам";
  const dated = `${whole(upcoming.passive_income)} по датам`;
  if (snapshot && upcoming.from_date < snapshot) return `${dated} · нет снимка на начало периода`;
  if (upcoming.deposit_estimates?.length === 0) return `${dated} · нет снимков вкладов`;
  return upcoming.deposit_interest_estimate &&
    upcoming.deposit_estimates?.some((row) => row.included_in_forecast)
    ? `${dated} + ≈ ${whole(upcoming.deposit_interest_estimate)} по вкладам`
    : dated;
}

function forecastMonths(ladder?: CashFlowLadder) {
  const months = ladder?.months ?? [];
  const items = ladder?.period?.final_month_items;
  if (!items?.length) return months;
  // Dated payments can spill into a thirteenth month without a deposit estimate.
  const [year, month] = items[0].expected_date.split("-").map(Number);
  return [...months, { year, month, items, deposit_interest: null }];
}

export function IncomeOverview({
  selection,
  calendar,
  month,
  data,
  comparison,
  ladder,
  loading,
  ladderLoading,
  coverageLoading,
  retry,
}: {
  selection: PayoutSelection;
  calendar?: string;
  month: ReportingMonth;
  data?: TotalIncome;
  comparison?: CoverageView;
  ladder?: CashFlowLadder;
  loading: boolean;
  coverageLoading: boolean;
  ladderLoading: boolean;
  retry: () => void;
}) {
  const [mode, setMode] = useState<keyof typeof titles>("income");
  const [months, setMonths] = useState<number>(12);
  const coverage = comparison?.summary.coverage;
  const window = data?.windows.rolling_12;
  const period = ladder && periodInfo(ladder, selection.range);
  const forecastRows = forecastMonths(ladder);
  const hasSnapshots = hasDepositSnapshots(ladder);
  const hasInterest = forecastRows.some(hasDatedInterest);
  const expected = period?.income;
  const base = expenseBase(coverage);
  const actualPct = comparison?.actualPct;
  const covering = mode === "coverage";
  const forecast = mode === "forecast";
  const columns: IncomeColumn[] = forecast
    ? forecastRows.map((row) => {
        const label = formatMonth(row.year, row.month);
        const key = `${row.year}-${String(row.month).padStart(2, "0")}`;
        const monthEvidence = ladder?.forecast?.months.find((entry) => entry.month === key);
        const dated = monthEvidence
          ? monthEvidence.dated_income === null
            ? null
            : { amount: monthEvidence.dated_income, currency: "RUB" }
          : payoutEvidence(row.items, incompleteMonth(ladder, key)).income
            ? datedMonthlyIncome(row)
            : null;
        const content = (
          <>
            <b>{label}</b>
            <strong>{dated ? `По датам · ${moneyText(dated)}` : "Нет датированных выплат"}</strong>
            {hasSnapshots && row.deposit_interest && monthEvidence?.deposit_estimate !== null && (
              <span>Проценты без даты · ≈ {moneyText(row.deposit_interest)}</span>
            )}
          </>
        );
        return {
          key,
          label,
          tick: shortMonthLabel(row.year, row.month, false),
          values: [
            dated?.amount ?? null,
            hasSnapshots && monthEvidence?.deposit_estimate !== null
              ? (row.deposit_interest?.amount ?? null)
              : null,
          ],
          content,
          detail: (
            <>
              {content}
              {calendar && <Link to={payoutMonthLink(calendar, key)}>Выплаты за месяц →</Link>}
            </>
          ),
        };
      })
    : historyColumns(data, months, covering ? comparison : undefined);
  const caption = titles[mode];

  return (
    <MetricStrip
      label="Главные показатели дохода"
      items={[
        {
          label: "Доход в месяц",
          icon: "bars",
          selected: mode === "income",
          onSelect: () => setMode("income"),
          value: whole(window?.monthly_average, "—"),
          note: window
            ? "Среднее за " +
              window.months_observed +
              " из 12 мес." +
              (window.estimate_months ? " · с оценкой" : "")
            : loading
              ? "Загружаем доходы…"
              : "Нет данных",
        },
        {
          label: "Покрытие обязательных расходов",
          icon: "bars",
          selected: covering,
          onSelect: () => setMode("coverage"),
          value: pct(actualPct),
          note: coverageLoading ? (
            "Проверяем покрытие…"
          ) : comparison ? (
            <CoverageNotes view={comparison} />
          ) : (
            "Нет данных"
          ),
        },
        {
          label:
            selection.range === 12
              ? "По датам за 12 месяцев"
              : `${selection.report || selection.historical ? "План" : "Ждём"} за ${selection.range} дней`,
          icon: (
            <svg
              aria-hidden="true"
              width="17"
              height="17"
              viewBox="0 0 20 20"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.4"
            >
              <path d="M3 4h14v13H3zM3 8h14M7 2v4m6-4v4M6 11h2m2 0h2m2 0h1M6 14h2m2 0h2" />
            </svg>
          ),
          selected: forecast,
          onSelect: () => setMode("forecast"),
          value: expected ? (
            <span data-testid="income-upcoming-passive" title={moneyText(expected)}>
              ≈ {whole(expected)}
            </span>
          ) : (
            "—"
          ),
          note: forecastNote(period, ladder?.as_of_date, ladderLoading),
        },
      ]}
    >
      <div className={styles.mainChart} data-mode={mode}>
        <div className={sheet.sectionHead}>
          <h2>{caption}</h2>
          {forecast ? (
            calendar && <Link to={calendar}>Календарь →</Link>
          ) : (
            <Segmented aria-label="Период графика доходов">
              {ranges.map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={months === value}
                  onClick={() => setMonths(value)}
                >
                  {label}
                </button>
              ))}
            </Segmented>
          )}
        </div>
        {forecast && ladderLoading ? (
          <UiV2Loading label="Загружаем прогноз…" />
        ) : covering && coverageLoading ? (
          <UiV2Loading label="Проверяем покрытие расходов…" />
        ) : loading && !forecast ? (
          <UiV2Loading label="Загружаем доходы…" />
        ) : !forecast && !data ? (
          <UiV2WidgetState title="Доходы временно недоступны" retry={retry} />
        ) : covering && !coverage ? (
          <UiV2WidgetState title="Покрытие расходов временно недоступно" />
        ) : covering && !base ? (
          <UiV2WidgetState title="Для расчёта нужны положительные обязательные расходы" />
        ) : columns.length &&
          columns.some((point) => point.values.some((value) => value != null)) ? (
          <IncomeColumns
            key={mode}
            label={caption}
            columns={columns}
            percent={covering}
            grouped={forecast && hasInterest}
            selected={forecast ? columns[0].key : String(month.id)}
            layers={
              forecast
                ? !hasSnapshots
                  ? [["По датам", "var(--c-bond)"]]
                  : [
                      ["По датам", "var(--c-bond)"],
                      ["Проценты без даты · оценка", "var(--c-dep)"],
                    ]
                : covering
                  ? [["За месяц", "var(--pos)"]]
                  : incomeLayers
            }
            reference={forecast ? null : covering ? actualPct : window?.monthly_average?.amount}
            projection={covering ? comparison?.forecastPct : null}
          />
        ) : (
          <UiV2WidgetState title="Нет данных за этот период" />
        )}
        {forecast && ladder && !hasSnapshots && (
          <p className={styles.caption}>
            {period && period.from < ladder.as_of_date
              ? "Снимок позже начала периода. Оценка процентов недоступна."
              : noDepositSnapshots}
          </p>
        )}
        {forecast && hasInterest && hasSnapshots && (
          <p className={styles.caption}>{interestNote}</p>
        )}
        {!forecast && (covering ? comparison && base : data) && (
          <div className={styles.caption}>
            {covering ? (
              <>
                Обязательные расходы · {formatMonth(month.year, month.month)} · {whole(base, "—")}
                {comparison?.limit && <span>{comparison.limit}</span>}
              </>
            ) : (
              <>
                Факт по месяцам · Среднее за {window?.months_observed} из 12 мес.
                {window?.bonus_smoothed_monthly &&
                toKopecks(window.bonus_smoothed_monthly.amount) !== 0n
                  ? " с распределённой премией"
                  : ""}{" "}
                · {whole(window?.monthly_average, "—")}
              </>
            )}
          </div>
        )}
      </div>
    </MetricStrip>
  );
}
