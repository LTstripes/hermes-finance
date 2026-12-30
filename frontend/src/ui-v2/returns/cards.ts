import { queryOptions } from "@tanstack/react-query";
import { apiRequest } from "../../api/client";
import type { InstrumentMetric } from "../../api/sourceReturns";
import {
  type AccountLink,
  type Detail,
  dateLabel,
  detailMatchesContext,
  type Metric,
  type Period,
} from "./model";
import { validDetailPeriod, validIsin } from "./navigation";
import type { CouponIncome } from "./overall";

export type PositionResults = {
  realized_result: InstrumentMetric<string>;
  unrealized_result: InstrumentMetric<string>;
  current_value: InstrumentMetric<string>;
  is_open: boolean | null;
  position_reason_codes: string[];
};
export type InstrumentAggregate = PositionResults & {
  pnl: InstrumentMetric<string>;
  simple_return: PositionRate;
  xirr: PositionRate;
};

export type HistoricalResult = {
  opening_date: string;
  closing_date: string;
  basis: "closed_from_zero_linked_cash_including_nkd_and_fees";
  known_subtotal: InstrumentMetric<string>;
};

export type CleanInstrument = Partial<PositionResults> & {
  historical_result?: HistoricalResult | null;
  isin: string;
  opening_date: string;
  closing_date: string;
  opening_value: InstrumentMetric<string>;
  closing_value: InstrumentMetric<string>;
  buys: InstrumentMetric<string>;
  sells: InstrumentMetric<string>;
  coupons: InstrumentMetric<string>;
  dividends: InstrumentMetric<string>;
  payouts: InstrumentMetric<string>;
  redemption: InstrumentMetric<string>;
  valuation_and_trades: InstrumentMetric<string>;
  known_result: InstrumentMetric<string>;
  pnl: InstrumentMetric<string>;
  modified_dietz: InstrumentMetric<string>;
  simple_return?: PositionRate;
  xirr?: PositionRate;
};

/** A server position rate: simple on invested, or annual XIRR (fraction, 0.1 = 10%). */
export type PositionRate = InstrumentMetric<string> & {
  method: "simple_return" | "xirr";
  annualized: boolean;
  invested_kopecks: string | null;
  start_date: string | null;
  end_date: string;
  holding_days: number | null;
  holding_end_date?: string | null;
  weighted_holding_days: string | null;
};

export function positionRateMetric(rate: PositionRate): Metric {
  return { ...cleanMetric(rate, true), method: rate.method };
}

export function positionRatePeriod(rate?: PositionRate | null): string | undefined {
  if (!rate?.start_date) return undefined;
  const end = rate.holding_end_date ?? rate.end_date;
  return `Владение: ${dateLabel(rate.start_date)} — ${dateLabel(end)}${
    end !== rate.end_date ? ` · выплаты учтены по ${dateLabel(rate.end_date)}` : ""
  }`;
}

export function cleanMetric(value: InstrumentMetric<string>, rate = false): Metric {
  return {
    value: value.value,
    unit: rate ? "fraction" : "kopecks",
    method: rate ? "modified_dietz" : "clean_instrument_return_v1",
    estimate: value.status !== "supported",
    reason_codes: [
      ...value.reason_codes,
      ...value.assumptions,
      ...(value.status === "partial" ? ["clean_partial_result"] : []),
    ],
  };
}

type SummaryPart = {
  value: string | null;
  known_kopecks: string | null;
  exclusions: { account_ref: string; reason_codes: string[] }[];
};

export type IsinSummary = {
  valuation_date: string | null;
  period_start: string | null;
  period_end: string | null;
  account_refs: string[];
  current_value: SummaryPart;
  coupons: SummaryPart;
  dividends: SummaryPart;
  payouts: SummaryPart;
  total_result: SummaryPart;
};

export function executionCheckNote(codes: string[]) {
  if (codes.includes("source_reader_unavailable"))
    return "Не удалось прочитать выписку. Проверь исходный отчёт брокера за этот период.";
  if (codes.includes("source_execution_not_accepted")) {
    const detail = codes.includes("trade_nkd_basis_unknown")
      ? " В отчёте не указано, входит ли НКД в сумму сделки."
      : codes.includes("trade_components_missing")
        ? " В выписке не хватает составляющих суммы сделки."
        : "";
    return `Сделка есть в выписке, но её исполнение не подтверждено.${detail} Сверь номер сделки, сумму и дату поставки в отчёте брокера по этому счёту.`;
  }
  if (codes.includes("accepted_execution_missing_from_source"))
    return "Принятая сделка не найдена в выписке для расчёта. Сверь номер сделки и дату поставки в отчёте брокера.";
  if (codes.includes("accepted_execution_conflict"))
    return "Условия принятой сделки расходятся с выпиской. Сверь сумму и даты оплаты и поставки.";
  if (codes.includes("accepted_quantity_mismatch"))
    return "Остаток по принятым операциям расходится с оценкой на конец периода. Сверь поставки и переводы по этому счёту.";
  return null;
}

export type HoldingReconciliation = {
  period_start: string;
  period_end: string;
  snapshot_date: string;
  opening_quantity: string | null;
  purchases_quantity: string | null;
  sales_quantity: string | null;
  non_trade_change: string | null;
  expected_quantity: string | null;
  closing_quantity: string | null;
  closing_basis: "snapshot" | "statement" | "proved_closed" | "unknown";
  quantity_matches: boolean | null;
  recorded_value_kopecks: string | null;
  return_value_kopecks: string | null;
  return_value_date: string | null;
  last_purchase_date: string | null;
  history_start: string | null;
  history_end: string | null;
  reason_codes: string[];
  executions: {
    execution_ref: string;
    execution_date: string;
    settlement_date: string | null;
    delivery_date: string | null;
    side: "buy" | "sell";
    quantity: string;
    return_status: "included" | "pending" | "outside_period" | "unavailable";
    purchase_ref: string | null;
    remaining_quantity: string | null;
    reason_codes: string[];
  }[];
};

type InstrumentHistoryGap = {
  contract_version: "returns_instrument_gap_v1";
  isin: string;
  name: string | null;
  short_name?: string | null;
  reason: "excluded_snapshots_only" | "no_history";
};

export type InstrumentCard = {
  has_reference?: boolean;
  isin_summary?: IsinSummary | null;
  aggregate?: InstrumentAggregate;
  contract_version: "returns_instrument_card_v2";
  isin: string;
  short_name?: string | null;
  name: string;
  kind: string | null;
  summary: {
    quantity: { value: string | null; partial: boolean; reason_codes: string[] };
    reported_value: Metric;
    valuation_dates: string[];
    pnl: Metric;
    coupons: Metric;
    dividends: Metric;
    payouts: Metric;
    valuation_and_trades: Metric;
    redemption: Metric;
    costs: Metric;
    taxes: Metric;
    rate: Metric;
    partial: boolean;
    reason_codes: string[];
  };
  accounts: {
    valuation_date: string | null;
    account_link?: AccountLink | null;
    scope: string;
    label: string;
    canonical_account_id: number | null;
    period: Period | null;
    proof_status: "current" | "stale" | "absent" | "conflict";
    included: boolean;
    exclusion_reason: string | null;
    reason_codes: string[];
    detail: Detail | null;
    clean?: CleanInstrument | null;
    ai_account_ref?: string | null;
    reconciliation?: HoldingReconciliation | null;
    payout_reconciliation?: {
      month: string;
      kind: "coupon" | "dividend";
      total_kopecks: string;
      allocated_kopecks: string;
      instrument_kopecks: string;
      unallocated_kopecks: string;
      reason_codes: string[];
    }[];
    purchases?:
      | {
          id: string;
          date: string;
          settlement_date: string;
          holding_days?: { start_date: string; minimum: number; maximum: number } | null;
          quantity: string;
          remaining_quantity: string | null;
          cost_kopecks: string | null;
          sale_proceeds_kopecks: string | null;
          value_kopecks: string | null;
          price_result_kopecks: string | null;
          return_fraction: string | null;
          total?: {
            status: "supported" | "unavailable";
            reason: "rights" | "commission" | "history" | "valuation" | null;
            payout_kopecks: string | null;
            buy_fee_kopecks: string | null;
            sell_fee_kopecks: string | null;
            result_kopecks: string | null;
            return_fraction: string | null;
          } | null;
          status: "supported" | "partial";
          reason_codes: string[];
        }[]
      | null;
  }[];
  reason_codes: string[];
};

/** Select one producer-owned account, never reuse another account's aggregate. */
export function selectCardScope(
  card: InstrumentCard,
  scope: string | null | undefined,
  start: string | null | undefined,
  end: string | null | undefined,
): { card: InstrumentCard | null; mismatch: boolean } {
  if (scope == null && start == null && end == null) return { card, mismatch: false };
  const matches = card.accounts.filter((account) => account.scope === scope);
  if (
    !scope ||
    matches.length !== 1 ||
    (start == null) !== (end == null) ||
    (start != null &&
      end != null &&
      (!validDetailPeriod({ start, end }) ||
        matches[0].period?.start !== start ||
        matches[0].period?.end !== end))
  )
    return { card: null, mismatch: true };
  const account = matches[0];
  const clean = account.clean;
  const empty = {
    ...card.summary.pnl,
    value: null,
    estimate: true,
    reason_codes: ["selected_components_incomplete"],
  };
  const metric = (key: keyof CleanInstrument): Metric => {
    const value = clean?.[key];
    return value && typeof value === "object" && "status" in value ? cleanMetric(value) : empty;
  };
  const quantity = account.detail?.closing_quantity ?? null;
  return {
    card: {
      ...card,
      aggregate:
        clean?.realized_result &&
        clean.unrealized_result &&
        clean.current_value &&
        clean.simple_return &&
        clean.xirr
          ? {
              ...clean,
              realized_result: clean.realized_result,
              unrealized_result: clean.unrealized_result,
              current_value: clean.current_value,
              is_open: clean.is_open ?? null,
              position_reason_codes: clean.position_reason_codes ?? [],
              simple_return: clean.simple_return,
              xirr: clean.xirr,
            }
          : undefined,
      accounts: [account],
      summary: {
        ...card.summary,
        quantity: {
          value: quantity,
          partial: true,
          reason_codes: quantity === null ? ["instrument_accounts_missing_or_excluded"] : [],
        },
        valuation_dates: account.valuation_date ? [account.valuation_date] : [],
        reported_value: metric("closing_value"),
        pnl:
          clean?.pnl.value !== null && clean?.pnl.value !== undefined
            ? metric("pnl")
            : metric("known_result"),
        coupons: metric("coupons"),
        dividends: metric("dividends"),
        payouts: metric("payouts"),
        valuation_and_trades: metric("valuation_and_trades"),
        redemption: metric("redemption"),
        costs: empty,
        taxes: empty,
        rate: clean ? cleanMetric(clean.modified_dietz, true) : { ...empty, unit: "fraction" },
        reason_codes: account.reason_codes,
      },
    },
    mismatch: false,
  };
}
export type IncomeKind = "coupon" | "dividend";
export type Income = {
  contract_version: "returns_income_v2";
  kind: IncomeKind;
  summary: CouponIncome;
  instruments: {
    isin: string;
    short_name?: string | null;
    name: string;
    amount: Metric;
    accounts: { scope: string; label: string; period: Period | null; amount: Metric }[];
  }[];
  events: {
    scope: string;
    label: string;
    isin: string | null;
    short_name?: string | null;
    name: string | null;
    date: string;
    amount: Metric;
  }[];
  reason_codes: string[];
};
export function instrumentCardQuery(isin: string, revision = 0) {
  return queryOptions({
    queryKey: ["returns", "instrument-card", isin, revision],
    queryFn: ({ signal }) => getInstrumentCard(isin, signal),
    enabled: validIsin(isin),
    staleTime: 5 * 60 * 1000,
  });
}

export async function getInstrumentCard(isin: string, signal: AbortSignal) {
  if (!validIsin(isin)) throw new Error("Invalid instrument identity");
  const value = await apiRequest<InstrumentCard | InstrumentHistoryGap>(
    `/api/returns/instrument-card?${new URLSearchParams({ isin })}`,
    { signal },
  );
  if (value.isin !== isin) throw new Error("Return card context mismatch");
  if (value.contract_version === "returns_instrument_gap_v1") {
    if (value.reason !== "excluded_snapshots_only" && value.reason !== "no_history")
      throw new Error("Unknown instrument history state");
    return value;
  }
  if (
    value.contract_version !== "returns_instrument_card_v2" ||
    value.accounts.some(
      (account) =>
        (account.clean &&
          (!validDetailPeriod(account.period) ||
            account.clean.isin !== isin ||
            account.clean.opening_date !== account.period.start ||
            account.clean.closing_date !== account.period.end)) ||
        (account.detail &&
          (!validDetailPeriod(account.period) ||
            !detailMatchesContext(account.detail, account.scope, account.period, isin))),
    )
  )
    throw new Error("Return card context mismatch");
  return {
    ...value,
    summary: {
      ...value.summary,
      payouts:
        value.summary.payouts ??
        ({
          value: null,
          unit: "kopecks",
          method: "clean_instrument_return_v1",
          estimate: true,
          reason_codes: ["selected_components_incomplete"],
        } satisfies Metric),
    },
  };
}
export async function getIncome(kind: IncomeKind, signal: AbortSignal) {
  const value = await apiRequest<Income>(`/api/returns/income?${new URLSearchParams({ kind })}`, {
    signal,
  });
  if (value.contract_version !== "returns_income_v2" || value.kind !== kind)
    throw new Error("Return income context mismatch");
  return value;
}
