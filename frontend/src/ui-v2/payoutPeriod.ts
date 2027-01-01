import type { CashFlowLadder, CashFlowLadderEvent, ReportingMonth } from "../api/types";
import { moneyText } from "./valueFormat";

export type PayoutRange = 14 | 30 | 12;

// A local business day must not jump back one day before UTC midnight.
export function localDay(now = new Date()) {
  return [now.getFullYear(), now.getMonth() + 1, now.getDate()]
    .map((part) => String(part).padStart(2, "0"))
    .join("-");
}

export function lastDay(exclusive: string) {
  const date = new Date(`${exclusive}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() - 1);
  return date.toISOString().slice(0, 10);
}

export function payoutVersion(params: URLSearchParams) {
  return params.get("payoutVersion")?.trim() || "v1";
}

export function payoutSelection(
  params: URLSearchParams,
  month: ReportingMonth | null,
  historical: boolean,
  fallback: PayoutRange,
) {
  const today = localDay();
  const start = params.get("payoutStart");
  const version = payoutVersion(params);
  const saved = historical || version !== "v1";
  const report = start === "report" || (start !== "today" && saved);
  const requested = params.get("payoutRange");
  const range =
    requested === "14" || requested === "30" || requested === "12"
      ? (Number(requested) as PayoutRange)
      : fallback;
  const from = report ? month?.snapshot_date : today;
  return {
    today,
    report,
    from,
    range,
    historical: saved,
    version,
    monthKey: params.get("payoutMonth"),
  };
}

export type PayoutSelection = ReturnType<typeof payoutSelection>;

export function payoutLink(
  path: "/v2/income" | "/v2/data/payouts",
  id: number,
  selection: PayoutSelection,
  monthKey = selection.monthKey,
) {
  const query = new URLSearchParams({
    month: String(id),
    payoutRange: String(selection.range),
    payoutStart: selection.report ? "report" : "today",
  });
  if (selection.historical) query.set("forecast", "history");
  if (selection.version !== "v1") query.set("payoutVersion", selection.version);
  if (monthKey) query.set("payoutMonth", monthKey);
  return `${path}?${query}`;
}

export function payoutWindow(ladder: CashFlowLadder, range: PayoutRange) {
  return range === 14 ? ladder.upcoming_14_days : range === 30 ? ladder.upcoming_30_days : null;
}

export function yearEvents(ladder: CashFlowLadder) {
  return [
    ...ladder.months.flatMap((row) => row.items),
    ...(ladder.period?.final_month_items ?? []),
  ];
}

type DatedItem = { flow_type: string; component?: string };

function isPrincipal(item: DatedItem) {
  return item.flow_type === "redemption" || item.component === "redemption_principal";
}

// An incomplete window containing only principal cannot prove zero income
// (and vice versa). A dated zero of the right kind is still evidence.
export function payoutEvidence(items: DatedItem[], incomplete: boolean) {
  return {
    income: !!items.length && (!incomplete || items.some((item) => !isPrincipal(item))),
    principal: !!items.length && (!incomplete || items.some(isPrincipal)),
  };
}

export function incompleteMonth(ladder: CashFlowLadder | null | undefined, key: string) {
  if (ladder?.forecast && !["confirmed_empty", "complete"].includes(ladder.forecast.status))
    return true;
  const period = ladder?.period;
  if (!period) return false;
  return (
    period.unknown_months.includes(key) ||
    (period.to_date > period.source_to_date && key >= period.source_to_date.slice(0, 7)) ||
    (period.from_date < ladder.as_of_date && key <= ladder.as_of_date.slice(0, 7))
  );
}

export function periodInfo(ladder: CashFlowLadder, range: PayoutRange) {
  const window = payoutWindow(ladder, range);
  const period = ladder.period;
  const from = window?.from_date ?? period?.from_date ?? ladder.upcoming_30_days.from_date;
  const to = window?.to_date ?? period?.to_date;
  const last = to && lastDay(to);
  const outside = !!period && !!to && to > period.source_to_date;
  const unresolved = period?.unresolved_dates
    ? period.unresolved_dates.some((day) => day >= from && day < (to ?? period.to_date))
    : period?.unknown_months.some(
        (month) => month >= from.slice(0, 7) && !!last && month <= last.slice(0, 7),
      );
  const items = window ? window.items : yearEvents(ladder);
  const annual = !window ? ladder.forecast : null;
  const incomplete =
    outside ||
    !!unresolved ||
    from < ladder.as_of_date ||
    (!!annual && !["confirmed_empty", "complete"].includes(annual.status));
  const known = payoutEvidence(items, incomplete);
  if (annual) {
    known.income = annual.totals.dated_income !== null;
    known.principal = annual.totals.principal !== null;
  }
  const estimate = window?.deposit_estimates?.some((row) => row.included_in_forecast)
    ? window.deposit_interest_estimate
    : null;
  return {
    from,
    last,
    outside,
    unresolved,
    items,
    annual,
    missingIncome: !known.income,
    incomplete,
    window,
    income: known.income
      ? (window?.forecast_passive_income ?? window?.passive_income ?? period?.passive_income)
      : estimate,
    principal: known.principal
      ? (window?.redemption_principal ?? period?.redemption_principal)
      : null,
  };
}

export function eventStatus(
  item: Pick<
    CashFlowLadderEvent,
    "expected_date" | "expected_tax_amount" | "is_confirmed" | "is_approximate"
  >,
  today: string,
) {
  return [
    item.expected_date < today
      ? "Поступление не подтверждено"
      : item.is_confirmed
        ? "План подтверждён"
        : item.is_approximate
          ? "Оценка"
          : "План",
    item.expected_tax_amount ? `Налог ${moneyText(item.expected_tax_amount)}` : "Налог неизвестен",
  ]
    .filter(Boolean)
    .join(" · ");
}
