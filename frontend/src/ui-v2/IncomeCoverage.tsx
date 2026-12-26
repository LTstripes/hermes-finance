import { useState, type ReactNode } from "react";
import type { TotalIncome } from "../api/totalIncome";
import type {
  IncomePlanCoverage,
  IncomePlanSummary,
  MoneyValue,
  PassiveIncomeHistory,
  PlanVsActualRow,
} from "../api/types";
import { SidePanel } from "../components/ui/SidePanel";
import { formatDate, formatMonth, formatMonthKey, formatPercent } from "../lib/format";
import { fromKopecks, moneySharePercent, rub, toKopecks } from "../lib/money";
import { moneyText } from "./valueFormat";
import { wholeMoneyText as whole } from "./wholeMoney";
import sheet from "./ReportSheet.module.css";
import styles from "./UiV2Income.module.css";

export const pct = (value?: string | null) =>
  formatPercent(value ?? null, { digits: 1, empty: "—" });

export function Amount({ value }: { value?: MoneyValue | null }) {
  return (
    <strong title={moneyText(value)} className={sheet.amount}>
      {whole(value, "—")}
    </strong>
  );
}

export function Row({
  title,
  note,
  children,
}: {
  title: ReactNode;
  note?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className={styles.line}>
      <div>
        {title}
        {note && <small>{note}</small>}
      </div>
      {children}
    </div>
  );
}

export const expenseBase = (coverage?: IncomePlanCoverage) =>
  coverage && toKopecks(coverage.mandatory_expenses.amount) > 0n
    ? coverage.mandatory_expenses
    : null;

export function monthlyShare(amount: MoneyValue | null | undefined, expense: MoneyValue | null) {
  if (!amount || !expense) return null;
  const value = amount.amount;
  return (
    (value.startsWith("-") ? "-" : "") +
    moneySharePercent(value.replace(/^-/, ""), expense.amount, 2)
  );
}

export function coverageView(
  summary: IncomePlanSummary,
  history?: PassiveIncomeHistory,
  budget?: PlanVsActualRow[],
  income?: TotalIncome,
) {
  const { month, coverage } = summary;
  const base = expenseBase(coverage);
  const average = history?.average;
  // TotalIncome already applies C03 eligibility to every month. The selected
  // report can still contain the raw fact outside that window.
  const monthActual = income?.points.find(
    (point) =>
      point.reporting_month_id === month.id &&
      point.year === month.year &&
      point.month === month.month,
  )?.passive_actual;
  const selected = history?.selected_report;
  const report =
    monthActual &&
    selected?.reporting_month_id === month.id &&
    selected.year === month.year &&
    selected.month === month.month &&
    selected.snapshot_date === month.snapshot_date &&
    toKopecks(selected.passive_income_actual.amount) === toKopecks(monthActual.amount) &&
    toKopecks(selected.breakdown.total_net_passive_income.amount) === toKopecks(monthActual.amount)
      ? selected
      : null;
  const measured =
    average?.count_months &&
    toKopecks(average.average.amount) === toKopecks(coverage.actual_average.amount);
  const actualPct = measured && base ? coverage.actual_mandatory_expense_coverage_pct : null;
  const forecastPct = base ? coverage.coverage_pct : null;
  const monthPct = monthlyShare(monthActual, base);
  const rows = budget?.filter((row) => row.expense_type === "mandatory");
  const knownTotal = rows?.reduce(
    (sum, row) => (row.actual ? sum + toKopecks(row.actual.amount) : sum),
    0n,
  );
  const total = toKopecks(coverage.mandatory_expenses.amount);
  const consistent = knownTotal === total;
  // A sum of zero is also the server's empty sum. Only actual rows confirm a zero.
  const missing = consistent && !rows?.some((row) => row.actual != null);
  const expenses = total === 0n && (!consistent || missing) ? null : coverage.mandatory_expenses;
  const limits: string[] = [];
  if (missing) limits.push("Обязательные расходы не заполнены.");
  else if (!consistent || summary.expense_report_partial === undefined) {
    limits.push("Состав расходов не подтверждён.");
  } else if (rows?.some((row) => !row.actual)) {
    limits.push("Не для всех обязательных статей указан факт.");
  }
  if (summary.expense_report_partial) limits.push("Выписки охватывают не весь месяц.");
  if (
    summary.expense_report_partial != null &&
    budget?.some((row) => row.expense_type === "other" && row.actual != null)
  ) {
    limits.push("Учтены только отмеченные обязательные расходы. Полнота разметки неизвестна.");
  }
  const limit = limits.join(" ");
  const difference =
    actualPct != null && base
      ? toKopecks(coverage.actual_average.amount) - toKopecks(base.amount)
      : null;
  const delta =
    difference == null ? null : rub(fromKopecks(difference < 0n ? -difference : difference));
  function gapLabel() {
    if (!expenses) return missing ? "Расходы не заполнены" : "Расходы не подтверждены";
    if (!base) return "Нет положительной базы расходов";
    if (difference == null) {
      return average?.count_months === 0 ? "Нет закрытой истории" : "Нет данных для среднего";
    }
    if (difference < 0n) {
      return `Не хватает ${whole(delta)}/мес.${limit ? " по известным расходам" : ""}`;
    }
    if (limit) return "Покрытие только по известной части";
    return difference === 0n
      ? "Доход равен учтённым расходам"
      : `Сверх учтённых расходов ${whole(delta)}/мес.`;
  }
  const period =
    average && measured ? `${average.count_months} из ${average.target_window_months} мес.` : null;
  return {
    summary,
    average,
    monthActual,
    expenses,
    report,
    rows: consistent ? rows : undefined,
    limit,
    actualPct,
    monthPct,
    forecastPct,
    gap: gapLabel(),
    delta,
    difference,
    period,
  };
}

export type CoverageView = ReturnType<typeof coverageView>;

export function CoverageNotes({ view }: { view: CoverageView }) {
  return (
    <span className={styles.coverageNotes}>
      <span title={moneyText(view.delta, "")}>{view.gap}</span>
      <span>В среднем{view.period && ` · ${view.period}`}</span>
      <span>
        За месяц {pct(view.monthPct)} · Прогноз {pct(view.forecastPct)}
      </span>
    </span>
  );
}

function Detail({ title, value }: { title: string; value?: MoneyValue | null }) {
  return (
    <Row title={title}>
      <strong className={sheet.amount}>{moneyText(value, "—")}</strong>
    </Row>
  );
}

const monthList = (keys: string[]) => keys.map((key) => formatMonthKey(key)).join(", ");

export function CoverageCard({ view }: { view: CoverageView }) {
  const [open, setOpen] = useState(false);
  const {
    summary: { month, coverage, forecast },
    expenses,
    monthActual,
    report,
    average,
    rows,
    actualPct,
    monthPct,
    forecastPct,
    limit,
  } = view;
  const expenseMonth = formatMonth(month.year, month.month);
  const actual = report?.breakdown;
  const components = forecast.breakdown;
  return (
    <section className={sheet.section} data-testid="income-coverage">
      <h2>Обязательные расходы</h2>
      <div>
        <Row title={expenseMonth} note="База для всех периодов">
          <Amount value={expenses} />
        </Row>
        {limit && <p className={sheet.muted}>{limit}</p>}
        <button type="button" className={styles.detailLink} onClick={() => setOpen(true)}>
          Факт и прогноз →
        </button>
      </div>
      <SidePanel title="Покрытие обязательных расходов" open={open} onClose={() => setOpen(false)}>
        <h3>Расходы · {expenseMonth}</h3>
        <Detail title="Учтено обязательных расходов" value={expenses} />
        {limit && <p className={sheet.muted}>{limit}</p>}
        {rows?.map((row) => (
          <Detail key={row.category} title={row.category} value={row.actual} />
        ))}
        <h3>
          За месяц · {expenseMonth} · {pct(monthPct)}
        </h3>
        <Detail title="Чистый пассивный доход" value={monthActual} />
        {actual && (
          <>
            <Detail title="Проценты по вкладам" value={actual.deposit_interest} />
            <Detail title="Купоны" value={actual.bond_coupons} />
            <Detail title="Дивиденды" value={actual.dividends} />
            <Detail title="Прочий доход от капитала" value={actual.other_capital_income} />
          </>
        )}
        <h3>В среднем · {pct(actualPct)}</h3>
        <Detail
          title="Пассивный доход в месяц"
          value={view.period ? coverage.actual_average : null}
        />
        {view.difference != null && view.difference !== 0n && (
          <Detail
            title={
              view.difference < 0n ? "До покрытия учтённых расходов" : "Сверх учтённых расходов"
            }
            value={view.delta}
          />
        )}
        {view.period && average ? (
          <p className={sheet.muted}>
            Закрытые отчёты · {view.period} · {monthList(average.months_used)}. Пропуски не
            учитываем.
          </p>
        ) : (
          <p className={sheet.muted}>Нет данных для среднего.</p>
        )}
        <h3>Прогноз · {pct(forecastPct)}</h3>
        <Detail title="В месяц" value={coverage.forecast_monthly} />
        {forecastPct != null && (
          <Detail
            title="Остаток по прогнозу"
            value={coverage.passive_income_minus_mandatory_expenses}
          />
        )}
        <Detail
          title={`Годовой прогноз по снимку от ${formatDate(month.snapshot_date)}`}
          value={forecast.annual_total}
        />
        <Detail title="Проценты за год" value={components.expected_deposit_interest} />
        <Detail title="Чистые купоны" value={components.expected_coupon_net} />
        {components.expected_coupon_announced &&
          toKopecks(components.expected_coupon_announced.amount) !== 0n && (
            <Detail
              title="Объявленные купоны до налога"
              value={components.expected_coupon_announced}
            />
          )}
        {components.expected_coupon_tax_unknown &&
          toKopecks(components.expected_coupon_tax_unknown.amount) !== 0n && (
            <Detail
              title="Купоны с неизвестным налогом"
              value={components.expected_coupon_tax_unknown}
            />
          )}
        <Detail
          title="Дивиденды за год по среднему"
          value={components.expected_dividend_component}
        />
        <Detail title="Прочий доход за год" value={components.other_expected_capital_income} />
        {forecast.dividend_month_keys_used.length > 0 && (
          <p className={sheet.muted}>
            Для дивидендов взяты отчёты · {monthList(forecast.dividend_month_keys_used)}.
          </p>
        )}
        {(expenses ? coverage.warnings : forecast.warnings).map((warning) => (
          <p className={sheet.muted} key={warning}>
            {warning}
          </p>
        ))}
      </SidePanel>
    </section>
  );
}
