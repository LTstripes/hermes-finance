import type {
  InvestmentAmount,
  InvestmentInstrument,
  InvestmentMonths,
  InvestmentPosition,
} from "../../api/investmentResults";
import type { Instrument } from "../../api/types";
import { compareDecimal } from "../returns/model";
import { resultHref } from "./investmentPresentation";

export const filters = {
  all: "Все",
  positive: "В плюсе",
  negative: "В минусе",
  zero: "Ноль",
  unknown: "Без оценки",
  known: "Известные",
  closed: "Закрытые",
  archived: "Архивные",
};
export const orders = {
  result: "По результату",
  impact: "По влиянию",
  value: "По стоимости",
  payouts: "По выплатам",
  name: "По названию",
  account: "По счёту",
  rate: "По годовой ставке",
};
type Filter = keyof typeof filters;
export type ResultOrder = keyof typeof orders;

export function orderParams(
  order: ResultOrder,
  ascending = order === "name" || order === "account",
) {
  return { order, asc: ascending ? "1" : null, page: null };
}

type Row = {
  group: InvestmentInstrument;
  amount?: string | null;
  account?: string;
  rateFraction?: string | null;
  holdings: { item: InvestmentPosition }[];
};

/** Shared with Home. Filters count instrument contributions before account expansion. */
export function resultTableLink(report: number, months: InvestmentMonths, filter: Filter = "all") {
  const extra: Record<string, string> = filter === "all" ? {} : { filter };
  return `${resultHref(report, months, { ...extra, order: "impact" })}#result-table`;
}

function rowSearch(query: string, catalogue: Instrument[]) {
  const term = query.trim().toLocaleLowerCase("ru");
  const contains = (text?: string | null) => text?.toLocaleLowerCase("ru").includes(term);
  // Identities are only search hints. Never regroup or attach amounts by ticker/name.
  const matches = catalogue.filter(
    (i) => contains(i.ticker) || contains(i.name) || contains(i.short_name),
  );
  const ids = new Set(matches.map((i) => i.id));
  const isins = new Set(matches.map((i) => i.isin));
  return (row: Row) =>
    !term ||
    contains(row.group.label) ||
    row.holdings.some(
      ({ item }) =>
        contains(item.label) ||
        contains(item.isin) ||
        (item.instrument_id != null
          ? ids.has(item.instrument_id)
          : item.isin && isins.has(item.isin)),
    );
}

function matchesFilter({ group }: Row, filter: Filter) {
  if (filter === "all") return true;
  if (filter === "closed") return group.closed === true;
  if (filter === "archived") return group.archived === true;
  if (filter === "unknown") return group.sign === "unknown" && !group.archived;
  return filter === "known" ? group.sign !== "unknown" : group.sign === filter;
}

function rowOrder(order: ResultOrder, ascending: boolean) {
  const key = ({ group, amount, account, rateFraction }: Row) => {
    if (order === "account") return account;
    if (order === "rate") return rateFraction;
    if (order === "value") return amount;
    if (order === "payouts") return group.totals.payouts.known_kopecks;
    if (group.sign === "unknown") return null;
    const result = group.totals.result.known_kopecks;
    return order === "impact" ? result?.replace(/^-/, "") : result;
  };
  const direction = ascending ? 1 : -1;
  return (a: Row, b: Row) => {
    const byName =
      a.group.label.localeCompare(b.group.label, "ru") || a.group.id.localeCompare(b.group.id);
    if (order === "name") return byName * direction;
    const x = key(a);
    const y = key(b);
    if (x == null || y == null) return x == null && y == null ? byName : x == null ? 1 : -1;
    return (
      (order === "account" ? x.localeCompare(y, "ru") : compareDecimal(x, y)) * direction || byName
    );
  };
}

/** Sum one breakdown only. Unknowns limit coverage, inapplicable components do not. */
function subtotal(rows: Row[], key: "result" | "payouts"): InvestmentAmount {
  let total: bigint | null = null;
  let incomplete = false;
  let estimate = false;
  for (const { group } of rows) {
    const amount = group.totals[key];
    if (amount.coverage === "not_applicable") continue;
    if (amount.coverage !== "complete") incomplete = true;
    if (amount.known_kopecks === null) continue;
    total = (total ?? 0n) + BigInt(amount.known_kopecks);
    if (amount.estimate) estimate = true;
  }
  return {
    known_kopecks: total?.toString() ?? null,
    coverage:
      total === null
        ? incomplete
          ? "unavailable"
          : "not_applicable"
        : incomplete
          ? "partial"
          : "complete",
    estimate,
    reason_codes: [],
  };
}

const pageSize = 25;

export function pageForIndex(index: number) {
  return index < 0 ? null : 1 + Math.floor(index / pageSize);
}

export function selectResults<T extends Row>(
  rows: T[],
  params: URLSearchParams,
  catalogue: Instrument[],
) {
  const query = params.get("q") ?? "";
  const filter =
    (Object.keys(filters) as Filter[]).find((key) => key === params.get("filter")) ?? "all";
  const order =
    (Object.keys(orders) as ResultOrder[]).find((key) => key === params.get("order")) ?? "result";
  const ascending = params.get("asc") === "1";
  const found = rows.filter(rowSearch(query, catalogue));
  const counts = (Object.keys(filters) as Filter[]).map((key) => ({
    key,
    label: filters[key],
    count: found.filter((row) => matchesFilter(row, key)).length,
  }));
  const selected = found
    .filter((row) => matchesFilter(row, filter))
    .sort(rowOrder(order, ascending));
  const total = selected.length;
  const currentIndex = selected.findIndex((row) => row.group.id === params.get("instrument"));
  const pages = Math.ceil(total / pageSize);
  const requested = Number(params.get("page"));
  const page =
    pageForIndex(currentIndex) ??
    (Number.isInteger(requested) && requested > 0 && requested <= pages ? requested : 1);
  const start = (page - 1) * pageSize;
  const active = Boolean(query.trim()) || filter !== "all";
  return {
    query,
    filter,
    order,
    ascending,
    counts,
    active,
    selected,
    total,
    current: selected[currentIndex],
    page,
    pages,
    start,
    visible: selected.slice(start, start + pageSize),
    totals:
      active && total
        ? { result: subtotal(selected, "result"), payouts: subtotal(selected, "payouts") }
        : null,
  };
}
