import { spendingVisualResponse } from "./spending-visual-fixtures";
import { payrollFixture } from "../src/test/monthSalaryTaxFixtures";
import type { InvestmentAssetClass, InvestmentMonths } from "../src/api/investmentResults";
import { investmentResultsFixture } from "../src/test/investmentResultsFixture";
import { totalIncomeFixture } from "../src/test/totalIncomeFixture";
import type { Route } from "@playwright/test";
import { homeSummaryFixture, overallFixture } from "../src/ui-v2/returns/overallFixtures";

import { makeUiV2ProviderCapabilities } from "../src/test/uiV2DataFixtures";
import { makeUiV2Comparison, makeUiV2PassiveHistory } from "../src/test/uiV2Fixtures";

const rub = (amount: string) => ({ amount, currency: "RUB" });

const longAccountName =
  "Синтетический брокерский счёт с очень длинным русским названием для проверки переноса";
const longInstrumentName =
  "Синтетическая облигация инфраструктурной компании с длинным наименованием выпуска";

export const syntheticMonths = Array.from({ length: 12 }, (_, index) => ({
  id: 12 - index,
  year: 2031,
  month: 12 - index,
  status: index === 0 ? "draft" : "closed",
  snapshot_date: `2031-${String(12 - index).padStart(2, "0")}-28`,
  source: "manual",
}));

export const syntheticAccounts = Array.from({ length: 11 }, (_, index) => ({
  id: index + 1,
  name:
    index === 0
      ? longAccountName
      : index === 10
        ? "Синтетический депозит для связанной пары"
        : `Синтетический счёт ${String(index + 1).padStart(2, "0")}`,
  account_type:
    index === 1 ? "iis" : index === 9 ? "savings" : index === 10 ? "deposit" : "brokerage",
  status: "active",
  external_code: index === 0 ? "SYNTHETIC-ACCOUNT-WITH-A-LONG-SOURCE-IDENTIFIER-0001" : null,
  include_in_capital: index !== 9,
  include_in_returns: true,
  notes: index === 0 ? "Только синтетические данные для визуального аудита." : null,
}));

const syntheticLinkedDebt = {
  id: 901,
  reporting_month_id: 12,
  debt_type: "credit_card",
  name: "Синтетическая кредитная карта",
  current_balance: rub("300000.00"),
  include_in_liquid_capital: true,
  linked_account_id: 11,
  annual_rate: "19.90",
  next_due_date: "2032-01-20",
  contract_end_date: null,
  notes: "Synthetic visual fixture.",
};

export const syntheticInstruments = Array.from({ length: 12 }, (_, index) => ({
  id: 101 + index,
  name:
    index === 0
      ? longInstrumentName
      : `Синтетический инструмент с длинной подписью ${String(index + 1).padStart(2, "0")}`,
  instrument_type: index % 2 === 0 ? "bond" : "stock",
  isin: `RU000SYN${String(index + 1).padStart(5, "0")}`,
  ticker: `SYNTHETIC-LONG-TICKER-${String(index + 1).padStart(2, "0")}`,
  moex_secid: null,
  currency: "RUB",
  nominal_value: rub("1000.00"),
  is_active: true,
  manual_price_allowed: true,
  notes: null,
}));

const dashboard = {
  month: syntheticMonths[0],
  kpis: {
    liquid_capital_net: rub("987654321098.76"),
    liquid_capital_delta: rub("123456789.01"),
    passive_income_actual: rub("9876543.21"),
    passive_income_delta: rub("-123456.78"),
    forecast_monthly_passive_income: rub("8765432.10"),
    forecast_annual_passive_income: rub("105185185.20"),
    passive_income_average: rub("7654321.09"),
    passive_income_average_months: 11,
    passive_income_average_complete: false,
    passive_income_history_start_month: "2031-01",
    passive_income_average_months_used: syntheticMonths
      .slice(1)
      .map((month) => `${month.year}-${String(month.month).padStart(2, "0")}`),
    goal_progress_pct: "98.75",
    goal_target: rub("10000000.00"),
    mandatory_expenses: rub("1234567.89"),
    mandatory_expense_coverage_pct: "709.98",
    actual_mandatory_expense_coverage_pct: "800.00",
    mortgage_balance: rub("123456789.01"),
    mortgage_coverage_pct: "800000.00",
  },
  summary: {
    forecast: {
      breakdown: {
        expected_deposit_interest: rub("99999999.99"),
        expected_coupon_net: rub("4444444.44"),
        expected_dividend_component: rub("740740.77"),
        other_expected_capital_income: rub("0.00"),
      },
      is_approximate: true,
      warnings: [
        "Синтетическое предупреждение с длинной русской формулировкой проверяет перенос текста внутри карточки и не содержит персональных значений.",
      ],
    },
    liquid_capital: {
      linked_pairs: [
        {
          debt_id: syntheticLinkedDebt.id,
          debt_name: syntheticLinkedDebt.name,
          debt_type: syntheticLinkedDebt.debt_type,
          debt_balance: syntheticLinkedDebt.current_balance,
          account_id: 11,
          account_name: syntheticAccounts[10].name,
          account_type: syntheticAccounts[10].account_type,
          account_balance: rub("1000000.00"),
          net_contribution: rub("700000.00"),
        },
      ],
    },
  },
  mortgage: {
    mortgage_balance: rub("123456789.01"),
    coverage_pct: "800000.00",
    gap: rub("987530864309.75"),
  },
  historical_series: syntheticMonths
    .slice(1)
    .reverse()
    .map((month, index) => ({
      year: month.year,
      month: month.month,
      reporting_month_id: month.id,
      liquid_capital_net: rub(String(700000000000 + index * 20000000000)),
      passive_income_actual: rub(String(5000000 + index * 250000)),
    })),
  asset_allocation: [
    { asset_class: "cash", amount: rub("123456789.01") },
    { asset_class: "deposits", amount: rub("234567890.12") },
    { asset_class: "stocks", amount: rub("345678901.23") },
    { asset_class: "bonds", amount: rub("456789012.34") },
    { asset_class: "gold_other", amount: rub("56789012.34") },
  ],
  asset_allocation_delta: [
    { asset_class: "cash", amount: rub("1234567.89") },
    { asset_class: "deposits", amount: rub("-2345678.90") },
    { asset_class: "stocks", amount: rub("3456789.01") },
    { asset_class: "bonds", amount: rub("0.00") },
    { asset_class: "gold_other", amount: rub("56789.12") },
  ],
  result_by_account: syntheticAccounts.slice(0, 6).map((account, index) => ({
    account_id: account.id,
    account_name: account.name,
    account_type: account.account_type,
    cash_income: rub(String(1000000 + index * 100000)),
    unrealized_result: rub(String(500000 + index * 50000)),
  })),
  result_by_instrument_class: [
    {
      instrument_type: "bond",
      market_value: rub("456789012.34"),
      cost_basis: rub("400000000.00"),
      unrealized_result: rub("56789012.34"),
      realized_result: rub("1234567.89"),
    },
  ],
  warnings: [],
  calculation_version: "synthetic-visual-audit",
};

// Reuse the v2 DTO fixtures with identities from this audit's month catalogue.
const closedReportComparison = makeUiV2Comparison();
for (const [snapshot, month] of [
  [closedReportComparison.current, syntheticMonths[1]],
  [closedReportComparison.previous, syntheticMonths[2]],
] as const) {
  if (snapshot) Object.assign(snapshot, { ...month, reporting_month_id: month.id });
}
const passiveIncomeHistory = makeUiV2PassiveHistory();
const passiveMonths = syntheticMonths.slice(1, 5).reverse();
passiveIncomeHistory.points.forEach((point, index) => {
  const month = passiveMonths[index];
  Object.assign(point, { ...month, reporting_month_id: month.id });
});
passiveIncomeHistory.average.months_used = passiveMonths.map(
  (month) => `${month.year}-${String(month.month).padStart(2, "0")}`,
);
passiveIncomeHistory.latest_closed_report_id = syntheticMonths[1].id;
if (passiveIncomeHistory.selected_report) {
  Object.assign(passiveIncomeHistory.selected_report, {
    ...syntheticMonths[1],
    reporting_month_id: syntheticMonths[1].id,
  });
}

const capitalComposition = {
  asset_classes: ["cash", "deposits", "stocks", "bonds", "gold_other"],
  points: syntheticMonths
    .slice(1)
    .reverse()
    .map((month, index) => ({
      reporting_month_id: month.id,
      year: month.year,
      month: month.month,
      snapshot_date: month.snapshot_date,
      allocation: dashboard.asset_allocation,
      liquid_assets_total: rub(String(800000000000 + index * 10000000000)),
      included_debts: rub("123456789.01"),
      liquid_capital_net: rub(String(799876543210 + index * 10000000000)),
    })),
};

export const syntheticXirrReasonCode = "not_computable_xirr_root_ambiguity";

const portfolioXirr = {
  metric: "xirr",
  scope: "portfolio",
  performance_currency: "RUB",
  value: null,
  value_unit: "percentage_points",
  annualized: true,
  period: { start_date: "2031-10-28", end_date: "2031-11-28" },
  availability: "not_computable",
  quality: "unavailable",
  reason_codes: [syntheticXirrReasonCode],
};

const portfolioTwrr = {
  metric: "twrr",
  scope: "portfolio",
  performance_currency: "RUB",
  value: null,
  value_unit: "percentage_points",
  annualized: false,
  period: { start_date: "2031-10-28", end_date: "2031-11-28" },
  availability: "not_computable",
  quality: "unavailable",
  reason_codes: ["not_computable_valuation_boundary_missing"],
};

const performanceAttribution = {
  contract: "PERF04A",
  contract_version: 1,
  metric: "value_change_after_external_flows",
  grain: "selected_scope",
  scope: "portfolio",
  account_id: null,
  period: { start_date: "2031-10-28", end_date: "2031-11-28" },
  performance_currency: "RUB",
  availability: "not_computable",
  quality: "unavailable",
  opening_value: null,
  closing_value: null,
  value: null,
  external_flow_summary: { contributions: null, withdrawals: null, signed_total: null },
  evidence: {
    opening_valuation: { availability: "not_computable", reason_codes: [] },
    closing_valuation: { availability: "not_computable", reason_codes: [] },
    scope_membership: { status: "unknown", reason_codes: [] },
    cash_boundary_coverage: { status: "unknown", reason_codes: [] },
    in_kind_boundary_coverage: { status: "unknown", reason_codes: [] },
    external_flows: { status: "unknown", reason_codes: [] },
  },
  reason_codes: ["not_computable_valuation_boundary_missing"],
};

const support = (status = "supported", reasonCodes: string[] = []) => ({
  status,
  reason_codes: reasonCodes,
});

const allocationMetric = {
  support: support(),
  denominator: rub("987654321098.76"),
  covered_amount: rub("987654320000.00"),
  unallocated_amount: rub("1098.76"),
  coverage_pct: "99.99",
  items: syntheticAccounts.slice(0, 8).map((account, index) => ({
    key: index === 0 ? "stock" : `account:${account.id}`,
    label: account.name,
    amount: rub(String(900000000000 - index * 10000000000)),
    share_pct: String(40 - index * 3.25),
    account_id: account.id,
    instrument_id: null,
    instrument_type: index % 2 === 0 ? "stock" : "bond",
  })),
  excluded: [
    {
      source_kind: "position",
      source_id: 999999,
      status: "unavailable",
      reason_codes: ["unsupported_position_valuation"],
    },
  ],
};

const concentrationMetric = {
  support: support(),
  denominator: rub("987654321098.76"),
  top_n: 5,
  top_amount: rub("777777777777.77"),
  top_share_pct: "78.75",
  items: syntheticInstruments.slice(0, 8).map((instrument, index) => ({
    key: `position:${instrument.id}`,
    label: `${syntheticAccounts[index % syntheticAccounts.length].name} / ${instrument.name}`,
    amount: rub(String(200000000000 - index * 10000000000)),
    share_pct: String(25 - index * 2.25),
    account_id: syntheticAccounts[index % syntheticAccounts.length].id,
    account_name: syntheticAccounts[index % syntheticAccounts.length].name,
    instrument_id: instrument.id,
    instrument_name: instrument.name,
    instrument_type: instrument.instrument_type,
    position_id: index + 1,
    event_count: index + 1,
    is_approximate: index === 1,
  })),
  excluded: [],
  is_approximate: true,
};

const riskAllocation = {
  reporting_month_id: syntheticMonths[0].id,
  as_of_date: syntheticMonths[0].snapshot_date,
  base_currency: "RUB",
  liquid_assets_total: rub("987654321098.76"),
  allocation_by_asset_class: {
    ...allocationMetric,
    items: [
      { ...allocationMetric.items[0], key: "stock", label: "stock" },
      { ...allocationMetric.items[1], key: "bond", label: "bond" },
      { ...allocationMetric.items[2], key: "deposits", label: "deposits" },
      { ...allocationMetric.items[3], key: "unknown_asset_class", label: "unknown" },
    ],
  },
  allocation_by_account: allocationMetric,
  top_positions: concentrationMetric,
  payout_concentration: { ...concentrationMetric, items: concentrationMetric.items.slice(0, 4) },
  redemption_concentration: {
    ...concentrationMetric,
    items: concentrationMetric.items.slice(2, 6),
  },
  support: {
    asset_class: support(),
    account: support(),
    issuer: support("unavailable", ["issuer_not_persisted"]),
    currency: support("unknown", ["currency_not_persisted"]),
    maturity: support("unavailable", ["maturity_not_persisted"]),
    broker: support("unavailable", ["broker_identity_not_persisted"]),
    bank: support("unavailable", ["bank_identity_not_persisted"]),
  },
};

const freshnessFamilyItems = syntheticInstruments.slice(0, 10).map((instrument, index) => ({
  item_kind: "quote",
  label: instrument.name,
  freshness_status: index % 2 === 0 ? "stale" : "current",
  source_kind: index % 2 === 0 ? "t_invest" : "manual",
  source_timestamp_kind: "price_date",
  source_date: `2031-12-${String(10 + index).padStart(2, "0")}`,
  source_datetime: null,
  fetched_at: "2031-12-22T10:00:00+00:00",
  import_apply_time: "2031-12-22T10:05:00+00:00",
  local_edit_time: "2031-12-22T10:06:00+00:00",
  reason_codes: index % 2 === 0 ? ["quote_stale"] : [],
  account_name: syntheticAccounts[index % syntheticAccounts.length].name,
  instrument_name: instrument.name,
}));

const freshness = {
  reporting_month: syntheticMonths[0],
  evaluated_on: "2031-12-28",
  quote_valuation_target_date: "2031-12-28",
  generated_at: "2031-12-28T12:00:00+00:00",
  providers: ["t_invest"],
  reasons: [
    {
      code: "quote_stale",
      severity: "warning",
      message:
        "Есть синтетические котировки старше окна актуальности; длинная формулировка проверяет перенос текста без выхода из панели.",
    },
  ],
  families: [
    {
      family_id: "market_quotes",
      title: "Рыночные котировки с длинными синтетическими наименованиями",
      status: "mixed",
      providers: ["t_invest"],
      coverage: {
        row_count: freshnessFamilyItems.length,
        current_count: 5,
        stale_count: 5,
        unavailable_count: 0,
        unknown_count: 0,
        missing_count: 0,
        manual_count: 5,
        provider_count: 5,
      },
      reasons: [
        {
          code: "quote_stale",
          severity: "warning",
          message: "Часть котировок устарела относительно выбранной даты оценки.",
        },
      ],
      items: freshnessFamilyItems,
    },
    {
      family_id: "manual_month_data",
      title: "Ручные данные месяца",
      status: "not_applicable",
      providers: [],
      coverage: {
        row_count: 1,
        current_count: 0,
        stale_count: 0,
        unavailable_count: 0,
        unknown_count: 0,
        missing_count: 0,
        manual_count: 1,
        provider_count: 0,
      },
      reasons: [],
      items: [],
    },
  ],
};

const monthlyCloseWorkflow = {
  contract_version: "monthly_close_workflow_v1",
  generated_at: "2031-12-28T12:00:00+00:00",
  month: syntheticMonths[0],
  recommended_step_id: "market_quotes",
  progress: { completed_or_skipped: 0, total_applicable: 1 },
  steps: [
    {
      id: "market_quotes",
      order: 1,
      title: "Обновить рыночные цены",
      state: "ready",
      applicability: "conditional",
      gate: "owner_decision",
      affects_close: false,
      why: "Сохранённого выбранного подтверждения нет; проверка запускается явным действием.",
      reason_codes: ["quote_not_applied"],
      primary_action: {
        id: "open_quote_preview",
        label: "Получить котировки",
        target: "open_panel",
      },
      secondary_actions: [],
      completion_basis: null,
      evidence_scope: "none",
      evidence_version: null,
      evidence_summary: { available: false, reason_code: "quote_not_applied" },
      stale: { is_stale: false, reason_codes: [] },
      diagnostics: {},
    },
  ],
  readiness: { can_close: false, hard_blocker_count: 1, warning_count: 0, reason_codes: [] },
  freshness: {
    available: true,
    evaluated_on: "2031-12-28",
    quote_valuation_target_date: "2031-12-28",
    families: [],
    reason_codes: [],
  },
  final_review: { available: false, reason_code: "not_available" },
  outlook: null,
  links: { month: "/v2/data/months/12", close_readiness: "", freshness: "" },
};

const taxPlanner = {
  contract_version: "tax_iis_planner_v1",
  tax_year: 2031,
  as_of: { reporting_month: syntheticMonths[0], selection_reason: "requested" },
  salary_tax: {
    tax_year: 2031,
    history_complete: false,
    history_coverage: "unavailable",
    available: false,
    opening_context_available: false,
    taxable_gross_ytd: null,
    current_marginal_bracket: null,
    current_marginal_rate_bps: null,
    next_threshold: null,
    distance_to_next_threshold: null,
    tax_bracket_source: "official_default",
    warning_codes: ["salary_tax_history_incomplete"],
  },
  iis_accounts: [
    {
      account_id: 2,
      account_name:
        "Синтетический индивидуальный инвестиционный счёт с длинным названием для проверки карточки",
      iis_type: "type_a",
      opened_at: "2031-01-01",
      eligible_close_at: "2036-01-01",
      contributions_by_tax_year: Array.from({ length: 6 }, (_, index) => ({
        tax_year: 2031 - index,
        amount: rub(String(400000 + index * 11111.11)),
        is_target_reached: index % 2 === 0,
      })),
      tax_benefits: {
        planned: rub("6000000.00"),
        submitted: rub("5000000.00"),
        received: rub("4000000.00"),
        rejected: rub("1000000.00"),
      },
    },
  ],
  warnings: ["salary_tax_history_incomplete"],
};

const monthSummary = {
  month: syntheticMonths[0],
  salary_tax: { tax: rub("1604938.26"), calculated_net: rub("10716049.63") },
  salary_actual_net: rub("10716049.63"),
  coverage: {
    mandatory_expenses: rub("1234567.89"),
    coverage_pct: "709.98",
    goal_target: rub("10000000.00"),
    goal_progress_pct: "98.75",
    warnings: [],
  },
};

const incomeRows = [
  {
    id: 1,
    reporting_month_id: syntheticMonths[0].id,
    income_type: "salary",
    name: "Зарплата",
    gross_amount: rub("12320987.89"),
    tax_amount: rub("1604938.26"),
    net_amount: rub("10716049.63"),
    received_at: "2031-12-25",
    is_recurring: true,
    include_in_cash_flow: true,
    include_in_passive_income: false,
    notes: null,
  },
];

const settings = {
  base_currency: "RUB",
  locale: "ru-RU",
  timezone: "Europe/Moscow",
  passive_income_goal: rub("10000000.00"),
  formula_version: "v1",
  passive_income_history_start_month: "2031-01",
};

const backups = [
  {
    id: "synthetic-backup-2031-12-28",
    name: "synthetic-finance-visual-audit.db",
    created_at: "2031-12-28T12:00:00+00:00",
    size_bytes: 987654321,
    source_database: { name: "synthetic-finance.db", size_bytes: 987654321 },
  },
];

export type AuditState = "content" | "empty" | "error";

const syntheticMonthPlate = { month: syntheticMonths[0], completed_steps: 6, total_steps: 10 };

/** Answers the shell month plate, so page specs keep their exact request lists. */
export async function fulfillMonthPlate(route: Route): Promise<boolean> {
  if (new URL(route.request().url()).pathname !== "/api/months/working-status") return false;
  await route.fulfill({ json: syntheticMonthPlate });
  return true;
}

export function syntheticApiResponse(
  url: URL,
  method: string,
  state: AuditState = "content",
): { status?: number; json: unknown } | null {
  const spending = spendingVisualResponse(url, method, state);
  if (spending) return spending;
  const path = url.pathname;
  if (path === "/api/returns/investment-results/holdings" && method === "GET")
    return { json: { contract_version: "investment_holdings_v1", instruments: [] } };
  if (path === "/api/returns/investment-results/monthly" && method === "GET") {
    const params = url.searchParams;
    const monthly = params.getAll("reporting_month_id").map((id) =>
      investmentResultsFixture({
        reportingMonthId: Number(id),
        months: [1],
        view: "summary",
        scopes: params.getAll("scope"),
        assetClasses: params.getAll("asset_class") as InvestmentAssetClass[],
      }),
    );
    if (params.has("detail_month_id")) {
      const detail = investmentResultsFixture({
        reportingMonthId: Number(params.get("detail_month_id")),
      });
      return { json: { monthly, detail } };
    }
    return {
      json: params.has("include_holdings")
        ? { monthly, holdings: { contract_version: "investment_holdings_v1", instruments: [] } }
        : monthly,
    };
  }
  if (path === "/api/returns/investment-results" && method === "GET") {
    const params = url.searchParams;
    const months = params.getAll("months").map(Number) as InvestmentMonths[];
    return {
      json: investmentResultsFixture({
        reportingMonthId: Number(params.get("reporting_month_id")),
        view: params.get("view") === "summary" ? "summary" : "detail",
        months: months.length ? months : undefined,
        scopes: params.getAll("scope"),
        assetClasses: params.getAll("asset_class") as InvestmentAssetClass[],
      }),
    };
  }
  if (path === "/api/returns/home-summary" && method === "GET")
    return { json: homeSummaryFixture() };
  if (path === "/api/returns/overall" && method === "GET") return { json: overallFixture() };
  if (path === "/api/health") return { json: { status: "ok", version: "0.7.0-synthetic" } };

  if (state === "error" && path === "/api/months") {
    return {
      status: 503,
      json: {
        error: {
          code: "synthetic_unavailable",
          message: "Синтетическая ошибка загрузки для проверки состояния интерфейса.",
          details: [],
        },
      },
    };
  }

  if (path === "/api/months/working-status" && method === "GET") {
    return {
      json: {
        month: state === "empty" ? null : syntheticMonths[0],
        completed_steps: state === "empty" ? 0 : 6,
        total_steps: 10,
      },
    };
  }
  if (path === "/api/months" && method === "GET") {
    return { json: state === "empty" ? [] : syntheticMonths };
  }
  if (path === "/api/broker-months" && method === "GET") return { json: [] };
  if (path === "/api/broker-months/intakes" && method === "GET") return { json: [] };
  if (/^\/api\/months\/\d+$/.test(path) && method === "GET") return { json: syntheticMonths[0] };
  if (/^\/api\/months\/\d+\/dashboard$/.test(path)) return { json: dashboard };
  if (/^\/api\/months\/\d+\/summary$/.test(path)) return { json: monthSummary };
  if (/^\/api\/months\/\d+\/freshness-provenance$/.test(path)) return { json: freshness };
  if (/^\/api\/months\/\d+\/close-readiness$/.test(path) && method === "GET") {
    return {
      json: {
        ...syntheticMonths[0],
        can_close: false,
        items: [
          {
            severity: "hard_blocker",
            code: "synthetic_missing_evidence",
            message: "Добавь недостающее подтверждение данных.",
            context: {},
          },
        ],
      },
    };
  }
  if (path === "/api/market-data/providers/capabilities" && method === "GET") {
    return { json: makeUiV2ProviderCapabilities() };
  }
  if (/^\/api\/months\/\d+\/close-workflow$/.test(path)) {
    return { json: monthlyCloseWorkflow };
  }
  if (path === "/api/analytics/closed-report-comparison" && method === "GET") {
    return { json: closedReportComparison };
  }
  if (path === "/api/analytics/total-income" && method === "GET")
    return { json: totalIncomeFixture(Number(url.searchParams.get("month_id") ?? 91)) };
  if (path === "/api/analytics/passive-income" && method === "GET") {
    return { json: passiveIncomeHistory };
  }
  if (path === "/api/analytics/capital-composition") return { json: capitalComposition };
  if (path === "/api/analytics/risk-allocation") return { json: riskAllocation };
  if (path === "/api/performance/readiness" && method === "GET") {
    const period = {
      start_date: url.searchParams.get("start_date"),
      end_date: url.searchParams.get("end_date"),
    };
    const context = {
      scope: "portfolio",
      account_id: null,
      ...period,
      performance_currency: "RUB",
    };
    return {
      json: {
        schema_version: 1,
        ...context,
        xirr: { ...portfolioXirr, account_id: null, period },
        twrr: { ...portfolioTwrr, account_id: null, period },
        evidence: {
          ...context,
          availability: "not_computable",
          reason_codes: ["not_computable_valuation_boundary_missing"],
          scope_membership: {
            status: "unknown",
            account_ids: [],
            missing_or_ambiguous_account_ids: [],
            reason_codes: [],
          },
          cash_boundary_coverage: {
            status: "unknown",
            account_ids: [],
            missing_or_incomplete_account_ids: [],
            reason_codes: [],
          },
          in_kind_boundary_coverage: {
            status: "unknown",
            account_ids: [],
            missing_or_incomplete_account_ids: [],
            reason_codes: [],
          },
        },
        diagnostics: [],
      },
    };
  }
  if (path === "/api/performance/xirr" && method === "GET") return { json: portfolioXirr };
  if (path === "/api/performance/twrr" && method === "GET") return { json: portfolioTwrr };
  if (path === "/api/performance/attribution" && method === "GET") {
    return { json: performanceAttribution };
  }
  if (path === "/api/accounts" && method === "GET") {
    return { json: state === "empty" ? [] : syntheticAccounts };
  }
  if (path === "/api/debts" && method === "GET") {
    return { json: state === "empty" ? [] : [syntheticLinkedDebt] };
  }
  if (path === "/api/instruments" && method === "GET") {
    return { json: state === "empty" ? [] : syntheticInstruments };
  }
  if (path === "/api/broker-identity-mappings" && method === "GET") {
    return { json: [] };
  }
  if (/^\/api\/instruments\/\d+\/market-mapping$/.test(path)) {
    const instrumentId = Number(path.split("/")[3]);
    return {
      json: {
        instrument_id: instrumentId,
        state: "mapped",
        identity: {
          provider: "t_invest",
          provider_instrument_id: `SYNTHETIC-PROVIDER-ID-${instrumentId}-${"X".repeat(24)}`,
          provider_venue_id: null,
        },
        instrument_isin:
          syntheticInstruments.find((item) => item.id === instrumentId)?.isin ?? null,
        legacy_moex_secid: null,
      },
    };
  }
  if (path === "/api/incomes") return { json: state === "empty" ? [] : incomeRows };
  if (path.startsWith("/api/incomes/payroll/"))
    return { json: payrollFixture(Number(path.split("/").at(-1))) };
  if (path === "/api/settings") return { json: settings };
  if (/^\/api\/tax-brackets\/\d+$/.test(path)) {
    const year = Number(path.split("/").at(-1));
    return {
      json: {
        year,
        effective_from: `${year}-01-01`,
        effective_to: `${year}-12-31`,
        source: "official_default",
        contract_version: "tax_brackets_year_v1",
        mutable: true,
        closed_months: [],
        brackets: [
          { threshold_from: rub("0.00"), threshold_to: rub("2400000.00"), rate_bps: 1300 },
          {
            threshold_from: rub("2400000.00"),
            threshold_to: rub("5000000.00"),
            rate_bps: 1500,
          },
        ],
      },
    };
  }
  if (/^\/api\/iis\/\d+\/profile$/.test(path)) {
    const accountId = Number(path.split("/")[3]);
    return {
      json: {
        id: accountId,
        account_id: accountId,
        iis_type: "type_a",
        opened_at: "2031-01-01",
        eligible_close_at: "2036-01-01",
        notes: null,
      },
    };
  }
  if (/^\/api\/iis\/\d+\/(contributions|benefits)$/.test(path)) return { json: [] };
  if (path === "/api/tax-iis-planner") return { json: taxPlanner };
  if (/^\/api\/owner-reference\/savings\/\d+$/.test(path) && method === "GET") {
    const report = syntheticMonths.find((m) => m.id === Number(path.split("/").at(-1)));
    return {
      json: {
        as_of: report?.snapshot_date,
        records: [
          {
            deposit_id: 1,
            account_id: 1,
            purpose: "liquid_reserve",
            access: "immediate",
            balance_kopecks: 3400000,
            free_after_obligation_kopecks: null,
          },
        ],
      },
    };
  }
  if (path === "/api/owner-reference/bonds" && method === "GET") {
    return {
      json: {
        as_of: "2026-10-31",
        counts: { current: 0, partial: 0, missing: 0, stale: 0 },
        records: [],
      },
    };
  }
  if (path === "/api/export/ai-spending-review/period" && method === "GET") {
    return { json: { first: "2026-01", last: "2026-10", months: 10 } };
  }
  if (path === "/api/backups" && method === "GET") return { json: backups };
  if (path === "/api/goals/summary") return { json: [] };
  if (path === "/api/goals" && method === "GET") return { json: [] };
  if (path === "/api/positions") return { json: [] };
  if (method === "GET" && path === "/api/months/12/draft-payouts") {
    return {
      json: {
        reporting_month_id: syntheticMonths[0].id,
        snapshot_date: syntheticMonths[0].snapshot_date,
        status: "draft",
        context_digest: "a".repeat(64),
        view_digest: "b".repeat(64),
        eligible_positions: 0,
        items: [],
      },
    };
  }
  if (path === "/api/months/12/cash-flow-ladder")
    return {
      json: {
        as_of_date: syntheticMonths[0].snapshot_date,
        forecast_version: "v1",
        months: [],
        upcoming_30_days: {
          from_date: "2031-12-28",
          to_date: "2032-01-27",
          items: [],
          passive_income: rub("0.00"),
          redemption_principal: rub("0.00"),
          deposit_interest_estimate: rub("0.00"),
          forecast_passive_income: rub("0.00"),
        },
      },
    };
  if (path === "/api/payouts/calendar") return { json: [] };
  if (/^\/api\/months\/\d+\/payout-refresh-status$/.test(path)) {
    return { json: { reporting_month_id: syntheticMonths[0].id, positions_changed: 0, items: [] } };
  }
  if (path === "/api/cash-balances/total") {
    return {
      json: {
        total: rub("0.00"),
        total_in_capital: rub("0.00"),
      },
    };
  }
  if (
    path === "/api/deposits" ||
    path === "/api/cash-balances" ||
    path === "/api/expenses" ||
    path === "/api/savings" ||
    path === "/api/planned-budget" ||
    path === "/api/planned-budget/comparison" ||
    path === "/api/properties" ||
    path === "/api/comments" ||
    path === "/api/investment-flows" ||
    path === "/api/expected-flows"
  ) {
    return { json: [] };
  }
  return null;
}
