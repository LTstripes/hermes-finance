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
        const amount =
          p.reporting_month_id === month.id
            ? comparison.report?.passive_income_actual
            : p.passive_actual;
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
          <span>Зарплата · {moneyText(p.salary_actual, "нет данных")}</span>
          <span>Премия · {moneyText(p.bonus_net)}</span>
          <span>Пассивный доход · {moneyText(p.passive_actual, "нет данных")}</span>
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

export function IncomeOverview({
  month,
  data,
  comparison,
  ladder,
  loading,
  ladderLoading,
  coverageLoading,
  retry,
}: {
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
  const upcoming = ladder?.upcoming_30_days;
  const hasSnapshots = hasDepositSnapshots(ladder);
  const hasInterest = !!ladder?.months.some(hasDatedInterest);
  const expected = upcoming?.forecast_passive_income ?? upcoming?.passive_income;
  const base = expenseBase(coverage);
  const actualPct = comparison?.actualPct;
  const covering = mode === "coverage";
  const forecast = mode === "forecast";
  const calendar = `/v2/data/payouts?month=${month.id}`;
  const columns: IncomeColumn[] = forecast
    ? (ladder?.months ?? []).map((row) => {
        const label = formatMonth(row.year, row.month);
        const key = `${row.year}-${String(row.month).padStart(2, "0")}`;
        const dated = datedMonthlyIncome(row);
        const content = (
          <>
            <b>{label}</b>
            <strong>По датам · {moneyText(dated)}</strong>
            {hasSnapshots && <span>Проценты без даты · ≈ {moneyText(row.deposit_interest)}</span>}
          </>
        );
        return {
          key,
          label,
          tick: shortMonthLabel(row.year, row.month, false),
          values: [dated.amount, hasSnapshots ? row.deposit_interest.amount : null],
          content,
          detail: (
            <>
              {content}
              <Link to={`${calendar}&payoutMonth=${key}`}>Выплаты за месяц →</Link>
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
          label: "Ждём за 30 дней",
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
          note: upcoming
            ? whole(upcoming.passive_income) +
              " по датам" +
              (upcoming.deposit_estimates?.length === 0
                ? " · нет снимков вкладов"
                : upcoming.deposit_interest_estimate
                  ? ` + ≈ ${whole(upcoming.deposit_interest_estimate)} по вкладам`
                  : "")
            : ladderLoading
              ? "Загружаем выплаты…"
              : "Нет данных",
        },
      ]}
    >
      <div className={styles.mainChart}>
        <div className={sheet.sectionHead}>
          <h2>{caption}</h2>
          {forecast ? (
            <Link to={calendar}>Календарь →</Link>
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
          <p className={styles.caption}>{noDepositSnapshots}</p>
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
