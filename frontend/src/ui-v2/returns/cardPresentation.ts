import type { InstrumentEvent } from "../../api/sourceReturns";
import type { InstrumentCard } from "./cards";
import { compareDecimal, type Metric, validDate } from "./model";

/** Back targets are local product pages; never navigate to a supplied external URL. */
export function instrumentBackTarget(value: string | null): string {
  if (!value || value.includes("\\") || [...value].some((letter) => letter.charCodeAt(0) < 32))
    return "/v2/returns";
  try {
    const url = new URL(value, "http://local.invalid");
    if (
      url.origin !== "http://local.invalid" ||
      !/^\/v2\/(?:returns(?:\/account)?|capital|data\/payouts)$/.test(url.pathname)
    )
      return "/v2/returns";
    // Older card URLs kept the open results panel in the return address.
    if (url.pathname === "/v2/returns" && url.searchParams.has("instrument"))
      url.searchParams.delete("instrument");
    return url.pathname + url.search + url.hash;
  } catch {
    return "/v2/returns";
  }
}

const integer = (value: string | null): value is string => value !== null && /^-?\d+$/.test(value);
export const hasAmount = (metric: Metric) => integer(metric.value);
export const nonzeroAmount = (metric: Metric) =>
  integer(metric.value) && BigInt(metric.value) !== 0n;

const zeroQuantity = (value: string | null) => value !== null && /^0(?:\.0+)?$/.test(value);
const knownQuantity = (value: string | null) => value !== null && /^\d+(?:\.\d+)?$/.test(value);
const quantityMetadata = new Set([
  "known_instrument_accounts_only",
  "instrument_account_valuation_dates_differ",
]);
/** The statement chain can establish closure even when the last report omits the row. */
export function confirmedClosed(account: InstrumentCard["accounts"][number]) {
  const { clean, detail } = account;
  return (
    account.included &&
    clean?.is_open === false &&
    !account.reason_codes.includes("source_account_identity_mapping_conflict") &&
    (!detail ||
      (zeroQuantity(detail.closing_quantity) &&
        (detail.analysis.closing.quantity === null ||
          zeroQuantity(detail.analysis.closing.quantity))))
  );
}

/** An eligible detail is not evidence of a known closing quantity. */
export function cardQuantityStatus(card: InstrumentCard) {
  const open = card.aggregate
    ? card.aggregate.is_open
    : card.accounts.length === 1
      ? card.accounts[0].clean?.is_open
      : undefined;
  if (open === null) return { partial: true, closed: false };
  if (open === false) {
    const closed =
      zeroQuantity(card.summary.quantity.value) &&
      card.accounts.length > 0 &&
      card.accounts.every(confirmedClosed);
    return { partial: !closed, closed };
  }
  const provenByBackend =
    !card.summary.quantity.partial && knownQuantity(card.summary.quantity.value);
  const partial =
    !provenByBackend &&
    (card.accounts.length === 0 ||
      !knownQuantity(card.summary.quantity.value) ||
      card.summary.quantity.reason_codes.some((code) => !quantityMetadata.has(code)) ||
      card.accounts.some((account) => {
        if (confirmedClosed(account)) return false;
        const { detail } = account;
        return (
          !account.included ||
          account.proof_status !== "current" ||
          !detail ||
          !knownQuantity(detail.closing_quantity) ||
          !knownQuantity(detail.analysis.closing.quantity) ||
          !detail.analysis.coverage.quantity.complete ||
          compareDecimal(detail.closing_quantity ?? "", detail.analysis.closing.quantity ?? "") !==
            0
        );
      }));
  const closed =
    open === undefined &&
    card.accounts.length > 0 &&
    !partial &&
    zeroQuantity(card.summary.quantity.value) &&
    card.accounts.every(
      (account) =>
        account.detail &&
        zeroQuantity(account.detail.closing_quantity) &&
        zeroQuantity(account.detail.analysis.closing.quantity) &&
        account.detail.analysis.coverage.quantity.complete &&
        account.detail.analysis.closing.reason_codes.length === 0,
    );
  return { partial, closed };
}

const bridgeComponents = [
  "valuation_and_trades",
  "coupons",
  "dividends",
  "redemption",
  "fees",
  "taxes",
] as const;
const authorityOnly = (codes: string[]) =>
  codes.every((code) => code === "source_sections_not_financially_accepted");
/** Completeness of account operands only; all financial values remain producer-owned. */
export function cardHasCompleteBreakdown(card: InstrumentCard) {
  const summary = card.summary;
  if (
    !card.accounts.length ||
    [
      summary.pnl,
      summary.valuation_and_trades,
      summary.coupons,
      summary.dividends,
      summary.redemption,
      summary.costs,
      summary.taxes,
    ].some((metric) => !hasAmount(metric) || metric.estimate || !authorityOnly(metric.reason_codes))
  )
    return false;
  return card.accounts.every((account) => {
    const detail = account.detail;
    const sourceOnlyEstimate =
      !!detail &&
      !!account.period &&
      detail.analysis.contract_version === "instrument_return_v2" &&
      detail.analysis.opening_date === account.period.start &&
      detail.analysis.closing_date === account.period.end &&
      detail.analysis.assumptions.length === 1 &&
      detail.analysis.assumptions[0] === "source_only_xml_pdf";
    if (
      !account.included ||
      account.proof_status !== "current" ||
      !detail ||
      !hasAmount(detail.pnl) ||
      (detail.pnl.estimate && !sourceOnlyEstimate) ||
      detail.pnl.value !== detail.analysis.pnl.value
    )
      return false;
    return [
      detail.analysis.pnl,
      ...bridgeComponents.map((key) => detail.analysis.components[key]),
    ].every(
      (metric) =>
        integer(metric.value) &&
        (metric.status === "supported" || metric.status === "provisional") &&
        authorityOnly(metric.reason_codes) &&
        metric.assumptions.length === 0,
    );
  });
}

export type CardOperation = {
  key: string;
  account: string;
  scope: string;
  date: string;
  side: "BUY" | "SELL";
  quantity: string;
  amount: string;
};

/** Cash-only BUY/SELL components (including NKD) are not additional trades. */
export function cardOperations(accounts: InstrumentCard["accounts"]): CardOperation[] {
  return accounts
    .flatMap((account) =>
      (account.detail?.analysis.events ?? []).flatMap((event: InstrumentEvent<string>) => {
        if (
          !event.current ||
          !event.counted ||
          (event.kind !== "BUY" && event.kind !== "SELL") ||
          !event.native_identity ||
          !event.event_date ||
          !validDate(event.event_date) ||
          event.effective_isin !== account.detail?.isin ||
          !event.quantity_delta ||
          !/^-?\d+(?:\.\d+)?$/.test(event.quantity_delta) ||
          /^-?0(?:\.0+)?$/.test(event.quantity_delta) ||
          !integer(event.native_trade_amount_kopecks) ||
          BigInt(event.native_trade_amount_kopecks) < 0n ||
          (event.kind === "BUY" && event.quantity_delta.startsWith("-")) ||
          (event.kind === "SELL" && !event.quantity_delta.startsWith("-"))
        )
          return [];
        return [
          {
            key: `${account.scope}/${event.event_key}`,
            account: account.label,
            scope: account.scope,
            date: event.event_date,
            side: event.kind,
            quantity: event.quantity_delta.replace(/^-/, ""),
            amount: event.native_trade_amount_kopecks,
          },
        ];
      }),
    )
    .sort((a, b) => b.date.localeCompare(a.date) || a.key.localeCompare(b.key));
}
