import { apiRequest } from "../../api/client";
import type { ReturnAccountLink, ReturnPeriod } from "../../api/returnAccount";
import type { InstrumentAnalysis } from "../../api/sourceReturns";
import { formatMoney, formatMoneyDelta } from "../../lib/format";
import { fromKopecks } from "../../lib/money";
import { formatSourceReturnRate } from "../../lib/sourceReturnFormat";
import { percentText } from "../valueFormat";
import { wholeMoneyDeltaText, wholeMoneyText } from "../wholeMoney";
import type { ReturnBreakdown } from "./breakdown";
import type { CleanInstrument } from "./cards";

export type Period = ReturnPeriod;
export type Metric = {
  value: string | null;
  reason_codes: string[];
  method: string;
  unit: "kopecks" | "fraction" | "percentage_points";
  estimate: boolean;
};
export type AccountLink = ReturnAccountLink;
export type Result = {
  conditional_pnl?: Metric;
  conditional_rate?: Metric;
  valuation_date: string | null;
  account_link?: AccountLink | null;
  period: Period;
  pnl: Metric;
  rate: Metric;
  coupons: Metric;
  dividends: Metric;
};
export type Instrument = Omit<Result, "period"> & {
  isin: string;
  short_name?: string | null;
  name: string;
  kind: string | null;
  period: Period;
  conditional: boolean;
};
export type Context = {
  scope_aliases?: Record<string, string>;
  source_periods: Record<string, Period[]>;
  statement_ranges?: Record<string, Period[]>;
  source_history_periods?: Record<string, Period>;
  accounts: {
    id: string;
    label: string;
    basis: "statements" | "accepted";
    account_link?: AccountLink | null;
  }[];
  default_period: Period | null;
  closed_periods: Period[];
};
export type AcceptedIncomeAmounts = {
  net_kopecks: string | null;
  gross_kopecks: string | null;
  tax_kopecks: string | null;
  fees_kopecks: string | null;
  coupons_kopecks: string | null;
  dividends_kopecks: string | null;
};
export type AcceptedIncome = AcceptedIncomeAmounts & {
  partial: true;
  reason_codes: string[];
  instruments: (AcceptedIncomeAmounts & {
    id: string;
    account: string;
    short_name?: string | null;
    name: string;
    isin: string | null;
  })[];
};
export type PortfolioAccount = {
  id: number;
  name: string;
  account_type: "brokerage" | "iis" | "deposit" | "savings" | "cash" | "other";
  for_statements: boolean;
  membership: "included" | "excluded" | "unknown" | "changed";
  opening_assets: ("gold" | "deposit" | "savings")[];
  closing_assets: ("gold" | "deposit" | "savings")[];
};
export type Overview = {
  portfolio_scope?: { accounts: PortfolioAccount[]; reporting_month_id: number | null } | null;
  portfolio_return_unavailable_reason?: "portfolio_monthly_return_not_supported" | null;
  contract_version?: "returns_source_v2" | "returns_capital_v1";
  account_link?: AccountLink | null;
  scope: string;
  breakdown?: ReturnBreakdown | null;
  accepted_income?: AcceptedIncome | null;
  selected: Result;
  all_history: Result | null;
  available_months_total?: AvailableMonths | null;
  selected_available_months_total?: AvailableMonths | null;
  history: Result[];
  periods: Period[];
  instruments: Instrument[];
  instrument_reason_codes: string[];
  proof_status: string;
};
export type AvailableMonths = {
  valuation_date: string | null;
  period: Period;
  partial: true;
  pnl: Metric;
  included: Period[];
  missing: { period: Period; reason_codes: string[] }[];
  covered_months: number;
  total_months: number;
};
export type Detail = Instrument & {
  credited_payouts?:
    | { event_key: string; kind: string; event_date: string; net_payout_kopecks: string }[]
    | null;
  contract_version?: "returns_source_detail_v2";
  clean?: CleanInstrument | null;
  analysis: InstrumentAnalysis<string>;
  scope: string;
  opening_quantity: string | null;
  closing_quantity: string | null;
  buys: Metric;
  sells: Metric;
  conditional_pnl: Metric;
  conditional_rate: Metric;
  reason_codes: string[];
  events: {
    ordinal: number;
    kind: string;
    date: string | null;
    cash_date: string | null;
    quantity_date: string | null;
    quantity: string | null;
    amount: Metric;
    counted: boolean;
  }[];
};
export const unavailable: Metric = {
  value: null,
  reason_codes: [],
  method: "",
  unit: "kopecks",
  estimate: false,
};
export const periodKey = (p: Period) => `${p.start}/${p.end}`;
export const samePeriod = (a: Period, b: Period) => periodKey(a) === periodKey(b);
export function validDate(value: string) {
  return (
    /^\d{4}-\d{2}-\d{2}$/.test(value) &&
    !Number.isNaN(Date.parse(value)) &&
    new Date(value).toISOString().slice(0, 10) === value
  );
}
export const dateLabel = (s: string) => s.split("-").reverse().join(".");
export const periodLabel = (p: Period) => `${dateLabel(p.start)} — ${dateLabel(p.end)}`;
export const monthLabel = (p: Period) =>
  new Intl.DateTimeFormat("ru-RU", {
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(`${p.end}T00:00:00Z`));

function decimal(value: string) {
  const m = /^(-?)(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d{1,3}))?$/.exec(value);
  if (!m) return null;
  const places = (m[3]?.length ?? 0) - Number(m[4] ?? 0);
  return { n: BigInt(`${m[1]}${m[2]}${m[3] ?? ""}`), places };
}
/** Exact ordering only, never a return calculation. */
export function compareDecimal(a: string, b: string) {
  const x = decimal(a);
  const y = decimal(b);
  if (!x || !y) return 0;
  const places = Math.max(x.places, y.places);
  const left = x.n * 10n ** BigInt(places - x.places);
  const right = y.n * 10n ** BigInt(places - y.places);
  return left < right ? -1 : left > right ? 1 : 0;
}
export function displayMetric(m: Metric, signed = false) {
  if (m.value == null || !decimal(m.value)) return "—";
  if (m.unit !== "kopecks") return formatSourceReturnRate(m.value, m.unit === "fraction");
  if (!/^-?\d+$/.test(m.value)) return "—";
  return (signed ? formatMoneyDelta : formatMoney)(fromKopecks(BigInt(m.value)));
}
/** Overview figures in whole rubles (P 12.2); the exact amount stays in details and titles. */
export function displayWhole(m: Metric, signed = false) {
  if (m.unit !== "kopecks" || m.value == null || !/^-?\d+$/.test(m.value))
    return displayMetric(m, signed);
  const value = { amount: fromKopecks(BigInt(m.value)), currency: "RUB" };
  return signed ? wholeMoneyDeltaText(value, "—") : wholeMoneyText(value, "—");
}
/** One decimal in the ordinary Returns path, shifting units without rounding twice. */
export function displayCompactRate(m: Metric, signed = true) {
  const value = m.value === null ? null : decimal(m.value);
  if (!value) return "—";
  const places = value.places - (m.unit === "fraction" ? 2 : 0);
  const negative = value.n < 0n;
  const digits = (negative ? -value.n : value.n).toString();
  const padded = places > 0 ? digits.padStart(places + 1, "0") : digits;
  const text =
    places > 0
      ? `${padded.slice(0, -places)}.${padded.slice(-places)}`
      : `${digits}${"0".repeat(-places)}`;
  return percentText(`${negative ? "-" : ""}${text}`, 1, { signed });
}
/** Sign of a known value for colour only (P 12.1). */
export function tone(m: Metric): "positive" | "negative" | undefined {
  if (m.value == null) return undefined;
  const sign = compareDecimal(m.value, "0");
  return sign > 0 ? "positive" : sign < 0 ? "negative" : undefined;
}
export function isPartialResult(metric: Metric) {
  return (
    metric.value !== null &&
    metric.reason_codes.some((code) =>
      ["clean_partial_result", "selected_components_incomplete"].includes(code),
    )
  );
}
export function ranked(
  rows: Instrument[],
  period: Period,
  mode: "pnl" | "rate",
  positive: boolean,
) {
  const methods =
    mode === "pnl" ? ["instrument_return_v2", "clean_instrument_return_v1"] : ["modified_dietz"];
  return rows
    .filter(
      (r) =>
        samePeriod(r.period, period) &&
        methods.includes(r[mode].method) &&
        (mode !== "rate" || !isPartialResult(r.rate)) &&
        r[mode].unit === (mode === "pnl" ? "kopecks" : "fraction") &&
        r[mode].value != null &&
        decimal(r[mode].value) &&
        compareDecimal(r[mode].value, "0") === (positive ? 1 : -1),
    )
    .sort(
      (a, b) =>
        (positive ? -1 : 1) * compareDecimal(a[mode].value ?? "0", b[mode].value ?? "0") ||
        a.isin.localeCompare(b.isin),
    )
    .slice(0, 5);
}
export const getContext = (signal: AbortSignal) =>
  apiRequest<Context>("/api/returns/context", { signal });
function query(scope: string, period: Period) {
  return new URLSearchParams({ scope, ...period });
}
export async function getOverview(scope: string, period: Period, signal: AbortSignal) {
  const value = await apiRequest<Overview>(`/api/returns/overview?${query(scope, period)}`, {
    signal,
  });
  if (
    value.scope !== scope ||
    (scope.startsWith("source:") && value.contract_version !== "returns_source_v2") ||
    !samePeriod(value.selected.period, period) ||
    value.instruments.some((r) => !samePeriod(r.period, period))
  )
    throw new Error("Return context mismatch");
  return value;
}
export async function getDetail(scope: string, period: Period, isin: string, signal: AbortSignal) {
  const params = query(scope, period);
  params.set("isin", isin);
  const value = await apiRequest<Detail>(`/api/returns/instrument?${params}`, { signal });
  if (
    value.contract_version !== "returns_source_detail_v2" ||
    !value.clean ||
    !detailMatchesContext(value, scope, period, isin)
  )
    throw new Error("Return context mismatch");
  return value;
}

export function detailMatchesContext(value: Detail, scope: string, period: Period, isin: string) {
  return (
    value.scope === scope &&
    value.isin === isin &&
    samePeriod(value.period, period) &&
    value.analysis?.contract_version === "instrument_return_v2" &&
    value.analysis.opening_date === period.start &&
    value.analysis.closing_date === period.end &&
    value.analysis.opening.date === period.start &&
    value.analysis.closing.date === period.end &&
    (value.contract_version !== "returns_source_detail_v2" ||
      (!!value.clean &&
        value.clean.isin === isin &&
        value.clean.opening_date === period.start &&
        value.clean.closing_date === period.end))
  );
}
