import type { Payroll } from "../api/payroll";

export function payrollFixture(monthId: number): Payroll {
  return {
    reporting_month_id: monthId,
    gross: { amount: "100000.00", state: "recorded", source: "salary_rows" },
    withheld: { amount: "14000.01", state: "recorded", source: "salary_rows" },
    net: { amount: "85999.99", state: "recorded", source: "salary_rows" },
    bank_salary: null,
    credits: null,
    salary_net_basis: "report_only",
    payroll_check: "aligned",
    estimated_tax: "14000.01",
    estimated_net: "85999.99",
    rates_bps: [1300, 1500],
    year_basis: "salary_only",
  };
}
