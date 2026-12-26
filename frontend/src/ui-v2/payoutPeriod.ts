import type { CashFlowLadder, CashFlowLadderEvent, ReportingMonth } from "../api/types";
import { formatDate } from "../lib/format";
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

export function payoutSelection(
  params: URLSearchParams,
  month: ReportingMonth | null,
  historical: boolean,
  fallback: PayoutRange,
) {
  const today = localDay();
  const start = params.get("payoutStart");
  const report = start === "report" || (start !== "today" && historical);
  const requested = params.get("payoutRange");
  const range =
    requested === "14" || requested === "30" || requested === "12"
      ? (Number(requested) as PayoutRange)
      : fallback;
  const from = report ? month?.snapshot_date : today;
  return { today, report, from, range, historical, monthKey: params.get("payoutMonth") };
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

export function periodInfo(ladder: CashFlowLadder, range: PayoutRange) {
  const window = payoutWindow(ladder, range);
  const period = ladder.period;
  const from = window?.from_date ?? period?.from_date ?? ladder.upcoming_30_days.from_date;
  const to = window?.to_date ?? period?.to_date;
  const last = to && lastDay(to);
  const outside = !!period && !!to && to > period.source_to_date;
  const unresolved = period?.unknown_months.some(
    (month) => month >= from.slice(0, 7) && last && month <= last.slice(0, 7),
  );
  const items = window ? window.items : yearEvents(ladder);
  // A check timestamp can describe just one position. Only saved events or
  // included deposit estimates provide an amount, including a real zero.
  const missing = !items.length;
  const estimate = window?.deposit_interest_estimate;
  const income =
    window?.forecast_passive_income ?? window?.passive_income ?? period?.passive_income;
  return {
    from,
    last,
    outside,
    unresolved,
    items,
    missing,
    window,
    income:
      missing && !(estimate && window?.deposit_estimates?.some((row) => row.included_in_forecast))
        ? null
        : income,
    principal: missing ? null : (window?.redemption_principal ?? period?.redemption_principal),
  };
}

export function eventStatus(
  item: Pick<
    CashFlowLadderEvent,
    "expected_date" | "expected_tax_amount" | "is_confirmed" | "is_approximate"
  > & { source_as_of_date?: string | null },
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
    item.source_as_of_date && `Источник от ${formatDate(item.source_as_of_date)}`,
  ]
    .filter(Boolean)
    .join(" · ");
}
