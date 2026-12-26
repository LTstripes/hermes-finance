import type {
  Account,
  CashBalance,
  DepositSnapshot,
  Instrument,
  MoneyValue,
  PortfolioSourceCoverage,
  PositionSnapshot,
} from "../api/types";
import type { RiskAllocationMetric } from "../api/riskAllocation";
import { toKopecks } from "../lib/money";
import { capitalUnavailable } from "../lib/portfolioCoverage";
import { POSITION_TYPE_LABELS } from "./assetClasses";
import { canonicalId, validIsin } from "./returns/navigation";

/**
 * Observe-only holdings rows for the native Capital page.
 *
 * Pure presentation mapping over already-fetched backend rows: no totals are
 * computed here, and the canonical class of a position follows the accepted
 * rule `stock → stocks`, `bond → bonds`, everything else → `gold_other`.
 */

export type HoldingKind = "cash" | "deposit" | "position";

export type HoldingRow = {
  key: string;
  kind: HoldingKind;
  name: string;
  /** Backend row context, not a capital-relevant fact. */
  contextLabel: string | null;
  accountId: number | null;
  instrumentId: number | null;
  isin: string | null;
  accountName: string | null;
  /** The row amount exactly as the backend returned it. */
  amount: MoneyValue;
  includeInCapital: boolean;
  assetClass: string;
};

export type HoldingFilter =
  | { kind: "class"; value: string; label: string }
  | { kind: "risk_class"; value: string; label: string }
  | { kind: "account"; value: string; label: string }
  | null;

export const UNASSIGNED_CASH_KEY = "unassigned_cash";

/** A complete set of known rows can still omit an entire account. */
export function allocationBasis(
  metric: RiskAllocationMetric,
  ...coverage: (PortfolioSourceCoverage | undefined)[]
) {
  const { denominator, items } = metric;
  const total = denominator && toKopecks(denominator.amount);
  const partial =
    !coverage.some((c) => c?.status === "complete") ||
    coverage.some(
      (c) =>
        c &&
        (capitalUnavailable(c) ||
          c.status !== "complete" ||
          c.source_account_financial_coverage?.status === "partial"),
    );
  const positive = total != null && total > 0n;
  const covered =
    positive &&
    !partial &&
    items.every(
      (i) => i.amount.currency === denominator?.currency && toKopecks(i.amount.amount) >= 0n,
    ) &&
    items.reduce((sum, i) => sum + toKopecks(i.amount.amount), 0n) === total;
  const classified =
    covered &&
    /^100(?:\.0+)?$/.test(metric.coverage_pct ?? "") &&
    metric.covered_amount != null &&
    toKopecks(metric.covered_amount.amount) === total &&
    metric.unallocated_amount != null &&
    toKopecks(metric.unallocated_amount.amount) === 0n &&
    items.every(
      (i) =>
        toKopecks(i.amount.amount) === 0n ||
        (i.key !== "unknown_asset_class" && i.share_pct != null),
    );
  return { positive, partial, covered, classified };
}

/** Sort existing amounts exactly; no monetary aggregate is derived. */
export function rankedHoldings(rows: HoldingRow[]): HoldingRow[] {
  return [...rows].sort((a, b) => {
    const left = toKopecks(a.amount.amount),
      right = toKopecks(b.amount.amount);
    return left === right ? a.key.localeCompare(b.key) : left > right ? -1 : 1;
  });
}

const RISK_POSITION_TYPES = new Set(["stock", "bond", "fund", "currency", "gold", "other"]);
export function isRiskAssetClass(value: string): boolean {
  return (
    RISK_POSITION_TYPES.has(value) || ["cash", "deposits", "unknown_asset_class"].includes(value)
  );
}

/** The risk dimension uses exact current catalogue types, not canonical capital unions. */
function riskClassMatches(row: HoldingRow, value: string): boolean {
  if (!row.includeInCapital || !isRiskAssetClass(value)) return false;
  if (value === "cash") return row.kind === "cash";
  if (value === "deposits") return row.kind === "deposit";
  if (row.kind !== "position") return false;
  if (value === "unknown_asset_class")
    return row.contextLabel === null || !RISK_POSITION_TYPES.has(row.contextLabel);
  return row.contextLabel === value;
}

/** Row context label of a holding row. Row context only — never a capital fact. */
export function holdingContextLabel(row: HoldingRow): string {
  if (row.kind === "cash") return "Деньги";
  if (row.kind === "deposit") return "Вклад";
  if (row.contextLabel === null) return "Позиция";
  return POSITION_TYPE_LABELS[row.contextLabel] ?? row.contextLabel;
}

export function accountBucketKey(accountId: number): string {
  return `account:${accountId}`;
}

/** Canonical liquid class of a brokerage position. */
export function assetClassForInstrumentType(instrumentType: string | null | undefined): string {
  if (instrumentType === "stock") return "stocks";
  if (instrumentType === "bond") return "bonds";
  return "gold_other";
}

const MISSING_ACCOUNT_NAME = "Счёт не найден";

function accountMaps(accounts: Account[]): {
  names: Map<number, string>;
  included: Map<number, boolean>;
} {
  return {
    names: new Map(accounts.map((account) => [account.id, account.name])),
    included: new Map(accounts.map((account) => [account.id, account.include_in_capital])),
  };
}

export function buildHoldingRows({
  accounts,
  cash,
  deposits,
  instruments,
  positions,
}: {
  accounts: Account[];
  cash: CashBalance[];
  deposits: DepositSnapshot[];
  instruments: Instrument[];
  positions: PositionSnapshot[];
}): HoldingRow[] {
  const accountInfo = accountMaps(accounts);
  const instrumentNames = new Map(
    instruments.map((item) => [
      item.id,
      item.short_name === undefined ? item.name : (item.short_name ?? "Без названия"),
    ]),
  );
  const instrumentTypes = new Map(instruments.map((item) => [item.id, item.instrument_type]));
  const uniqueInstruments = new Map<number, Instrument | null>();
  for (const instrument of instruments)
    uniqueInstruments.set(instrument.id, uniqueInstruments.has(instrument.id) ? null : instrument);

  const cashRows: HoldingRow[] = [...cash]
    .sort((a, b) => a.id - b.id)
    .map((row) => ({
      key: `cash-${row.id}`,
      kind: "cash",
      name: row.name,
      contextLabel: null,
      instrumentId: null,
      isin: null,
      accountId: row.account_id,
      accountName: row.account_id == null ? null : (accountInfo.names.get(row.account_id) ?? null),
      amount: row.amount,
      includeInCapital: row.include_in_capital,
      assetClass: "cash",
    }));

  const depositRows: HoldingRow[] = [...deposits]
    .sort((a, b) => a.account_id - b.account_id || a.id - b.id)
    .map((row) => ({
      key: `deposit-${row.id}`,
      kind: "deposit",
      name: row.name,
      contextLabel: null,
      instrumentId: null,
      isin: null,
      accountId: row.account_id,
      accountName: accountInfo.names.get(row.account_id) ?? MISSING_ACCOUNT_NAME,
      amount: row.balance,
      includeInCapital: accountInfo.included.get(row.account_id) ?? false,
      assetClass: "deposits",
    }));

  const positionRows: HoldingRow[] = [...positions]
    .sort((a, b) => a.account_id - b.account_id || a.instrument_id - b.instrument_id || a.id - b.id)
    .map((row) => {
      const instrumentType = instrumentTypes.get(row.instrument_id) ?? null;
      const instrument = uniqueInstruments.get(row.instrument_id);
      return {
        key: `position-${row.id}`,
        kind: "position",
        name:
          row.short_name === undefined
            ? (instrumentNames.get(row.instrument_id) ?? "Инструмент без названия в справочнике")
            : (row.short_name ?? "Без названия"),
        contextLabel: instrument?.instrument_type ?? null,
        instrumentId: row.instrument_id,
        isin: instrument?.isin ?? null,
        accountId: row.account_id,
        accountName: accountInfo.names.get(row.account_id) ?? MISSING_ACCOUNT_NAME,
        amount: row.market_value,
        includeInCapital: accountInfo.included.get(row.account_id) ?? false,
        assetClass: assetClassForInstrumentType(instrumentType),
      };
    });

  return [...cashRows, ...depositRows, ...positionRows];
}

/**
 * Presentation filter over already-fetched rows.
 *
 * A class filter matches every row of that canonical class, because the class
 * totals come from the backend read model. An account filter matches the
 * canonical R07-06A buckets: `unassigned_cash` covers included cash rows, and
 * `account:<id>` covers deposits and positions of that account.
 * The risk_class dimension is separate: exact current instrument type and
 * included rows only. It never aliases gold/funds/currency/other to gold_other.
 */
export function filterHoldingRows(rows: HoldingRow[], filter: HoldingFilter): HoldingRow[] {
  if (filter == null) return rows;
  if (filter.kind === "class") return rows.filter((row) => row.assetClass === filter.value);
  if (filter.kind === "risk_class")
    return rows.filter((row) => riskClassMatches(row, filter.value));
  if (filter.value === UNASSIGNED_CASH_KEY) {
    return rows.filter((row) => row.kind === "cash" && row.includeInCapital);
  }
  const accountId = Number(filter.value.slice("account:".length));
  if (!Number.isSafeInteger(accountId)) return [];
  return rows.filter(
    (row) => row.kind !== "cash" && row.accountId === accountId && row.includeInCapital,
  );
}

export function holdingReturnsNavigation(
  row: HoldingRow,
  back = "/v2/capital",
): {
  href: string | null;
  reason: string | null;
} {
  if (row.kind !== "position") return { href: null, reason: null };
  const accountId = canonicalId(row.accountId);
  const instrumentId = canonicalId(row.instrumentId);
  if (accountId === null || instrumentId === null)
    return {
      href: null,
      reason: "Для перехода нужны точные идентификаторы счёта и инструмента в справочнике.",
    };
  if (validIsin(row.isin))
    return {
      href: `/v2/returns/instrument/${row.isin}?${new URLSearchParams({ capital_account: String(accountId), back })}`,
      reason: null,
    };
  if (row.contextLabel === "gold" && row.isin === null)
    return {
      href: `/v2/returns?${new URLSearchParams({ capital_account: String(accountId), gold_instrument: String(instrumentId) })}#returns-gold`,
      reason: null,
    };
  return { href: null, reason: "Точный ISIN не подтверждён; переход к разбору недоступен." };
}
