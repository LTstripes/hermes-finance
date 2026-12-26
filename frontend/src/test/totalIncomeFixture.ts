import type { TotalIncome, TotalIncomeWindow } from "../api/totalIncome";
import type { PassiveIncomeHistory } from "../api/types";
import { moneySharePercent, sumMoneyAmounts } from "../lib/money";

const m = (amount: string) => ({ amount, currency: "RUB" });

/** Echoes the requested latest CLOSED id like the real API; defaults to the income fixture. */
export function totalIncomeFixture(latestClosedReportId = 91): TotalIncome {
  const window: TotalIncomeWindow = {
    from: "2031-01",
    to: "2031-07",
    months_observed: 4,
    months_used: ["2031-02", "2031-04", "2031-05", "2031-07"],
    salary_months: 4,
    passive_months: 3,
    bonus_months: 4,
    bonus_target_months: 12,
    estimate_months: 1,
    salary_sum: m("400000.00"),
    passive_sum: m("60000.00"),
    bonus_sum: m("0.00"),
    other_sum: m("900.00"),
    salary_monthly_average: m("100000.00"),
    passive_monthly_average: m("20000.00"),
    bonus_smoothed_monthly: m("0.00"),
    monthly_average: m("120000.00"),
    current_level: m("125000.00"),
    current_passive_months: 3,
    total_net: m("460000.00"),
    passive_share_pct: "16.7",
    warnings: [
      "Зарплата за 1 мес оценена по апрельской (04.2031)",
      "Пассивка учитывается с 04.2031",
    ],
  };
  return {
    latest_closed_report_id: latestClosedReportId,
    configured_start_month: "2031-04",
    points: [2, 4, 5, 7].map((month, index) => ({
      reporting_month_id: 88 + index,
      year: 2031,
      month,
      salary_net: m("100000.00"),
      salary_is_estimate: index === 0,
      salary_actual: index === 0 ? null : m("100000.00"),
      total_actual: index === 0 ? null : m("120000.00"),
      bonus_net: m("0.00"),
      passive_actual: index === 0 ? null : m("20000.00"),
      other_net: m("225.00"),
    })),
    windows: {
      calendar_year: structuredClone(window),
      rolling_12: { ...structuredClone(window), from: "2030-08" },
      all: { ...structuredClone(window), from: "2031-02" },
    },
  };
}

/** The income page serves both endpoints for the same synthetic closed reports. */
export function incomeSeriesFixture(history: PassiveIncomeHistory) {
  const data = totalIncomeFixture();
  data.configured_start_month = history.average.configured_start_month;
  data.points = data.points.flatMap((point) => {
    const month = history.points.find((p) => p.reporting_month_id === point.reporting_month_id);
    if (!month) return [];
    const passive = month.passive_income_actual;
    return [
      {
        ...point,
        passive_actual: passive,
        total_actual: point.salary_actual
          ? m(sumMoneyAmounts([point.salary_actual.amount, passive.amount]))
          : null,
      },
    ];
  });
  const salary = sumMoneyAmounts(data.points.map((p) => p.salary_net.amount));
  const passive = sumMoneyAmounts(data.points.map((p) => p.passive_actual?.amount));
  const total = sumMoneyAmounts([salary, passive]);
  const monthly = sumMoneyAmounts(["100000.00", history.average.average.amount]);
  for (const window of Object.values(data.windows)) {
    window.months_observed = data.points.length;
    window.salary_months = data.points.length;
    window.passive_months = data.points.length;
    window.current_passive_months = data.points.length;
    window.bonus_months = data.points.length;
    window.months_used = history.average.months_used;
    window.estimate_months = data.points.filter((p) => p.salary_is_estimate).length;
    window.warnings = window.warnings.slice(0, window.estimate_months);
    window.salary_sum = m(salary);
    window.passive_sum = m(passive);
    window.other_sum = m(sumMoneyAmounts(data.points.map((p) => p.other_net.amount)));
    window.passive_monthly_average = history.average.average;
    window.monthly_average = m(monthly);
    window.current_level = m(monthly);
    window.total_net = m(total);
    window.passive_share_pct = moneySharePercent(history.average.average.amount, monthly);
  }
  return data;
}
