import type { InstrumentEndpoint, InstrumentEvent } from "../../api/sourceReturns";
import { formatQuantity } from "../../lib/format";
import { reasonCopy } from "../../lib/reasonCopy";
import { money } from "../SourceInstrumentDetail";
import { confirmedClosed } from "./cardPresentation";
import type { CleanInstrument, InstrumentCard } from "./cards";
import styles from "./InstrumentCard.module.css";
import { compareDecimal, dateLabel, validDate } from "./model";
import { conflictingPayoutType, payoutExceptions } from "./payoutExceptions";

type Account = InstrumentCard["accounts"][number];
type Part = CleanInstrument["pnl"];

function comparable(part: Part): part is Part & { value: string } {
  return (
    part.value !== null &&
    /^-?\d+$/.test(part.value) &&
    (part.status === "supported" || part.status === "provisional")
  );
}

// Compare the supplied amounts only. No reconstructed cash flows or replacement result.
function matches(total: Part, added: Part[], deducted: Part[] = []) {
  if (![total, ...added, ...deducted].every(comparable)) return null;
  const sum = (parts: Part[]) => parts.reduce((n, part) => n + BigInt(part.value as string), 0n);
  return sum([total, ...deducted]) === sum(added);
}

function endpointCheck(point: InstrumentEndpoint<string>, part: Part, label: string) {
  // A reported bond price alone is not an economic value.
  if (part.value == null) return null;
  if (point.reason_codes.includes("bond_valuation_basis_unknown"))
    return `На ${label} периода не подтверждено, как в оценке учтён НКД.`;
  const value = point.economic_value_kopecks;
  if (point.reason_codes.length || value == null || !/^-?\d+$/.test(value))
    return `Нет сопоставимой оценки на ${label} периода.`;
  if (value !== part.value)
    return `Стоимость на ${label} периода расходится с оценкой на ${dateLabel(point.date)} (${money(value)}).`;
  return null;
}

function endpointGaps({ clean, detail }: Account, closingQuantity: string | null | undefined) {
  if (!clean || !detail) return [];
  const { opening, closing, coverage } = detail.analysis;
  const explained = new Set<string>();
  const gaps: string[] = [];
  for (const [point, part, label] of [
    [opening, clean.opening_value, "начало"],
    [closing, clean.closing_value, "конец"],
  ] as const) {
    // _clean_endpoint accepts a proved empty position without a printed value.
    if (
      /^-?0+(?:\.0+)?$/.test((point === closing ? closingQuantity : point.quantity) ?? "") &&
      (point.reported_value_kopecks === null || point.reported_value_kopecks === "0") &&
      point.economic_value_kopecks === null &&
      point.reason_codes.every(
        (code) => code === "bond_valuation_basis_unknown" || code === "missing_endpoint",
      ) &&
      comparable(part)
    ) {
      if (part.value !== "0")
        gaps.push(
          `Стоимость на ${label} периода расходится с нулевым остатком на ${dateLabel(point.date)}.`,
        );
      else {
        for (const code of point.reason_codes) explained.add(code);
      }
      continue;
    }
    const gap = endpointCheck(point, part, label);
    if (gap) gaps.push(gap);
  }
  if (
    !gaps.length &&
    [coverage.endpoints, coverage.valuation].some(
      ({ complete, reason_codes }) =>
        !complete &&
        (!reason_codes.length ||
          clean.opening_value.value == null ||
          clean.closing_value.value == null ||
          reason_codes.some((code) => !explained.has(code))),
    )
  )
    gaps.push("Не подтверждена стоимость на границах периода.");
  return gaps;
}

// As in clean_trade_date, the linked principal takes precedence over settlement.
function tradeDate(event: InstrumentEvent<string>) {
  let principal = event.cash_legs.filter((leg) => leg.role === "principal");
  if (!principal.length && event.attribution_basis === "native_money_group_bridge")
    principal = event.cash_legs.filter((leg) => leg.role === "native_money");
  const dates = new Set(principal.map((leg) => leg.date));
  return dates.size > 1 ? null : (principal[0]?.date ?? event.cash_settlement_date);
}

function operationGaps({ clean, detail, scope }: Account, bond: boolean) {
  if (!clean || !detail) return [];
  const inPeriod = (day: string) =>
    day > detail.period.start && day <= detail.period.end && validDate(day);
  const keys = new Set<string>();
  const trades = new Set<string>();
  const owners = new Map<string, InstrumentEvent<string>["kind"]>();
  const sides = new Set<string>();
  const gaps = new Set<string>();
  let redeemed: bigint | null = null;
  let ambiguousRedemption = false;
  for (const event of detail.analysis.events) {
    if (event.isin !== clean.isin || !event.current) continue;
    const trade = event.kind === "BUY" || event.kind === "SELL";
    const redemption = event.kind === "REDEMPTION";
    if (!trade && !redemption && event.kind !== "COUPON" && event.kind !== "DIVIDEND") continue;
    const legs = event.cash_legs.filter((leg) => inPeriod(leg.date));
    const day = trade ? tradeDate(event) : legs[0]?.date;
    if (!day || !inPeriod(day)) continue;
    if (
      `source:${event.native_source_account}` !== scope ||
      (event.effective_isin && event.effective_isin !== clean.isin)
    ) {
      gaps.add(`Не подтверждена привязка операции за ${dateLabel(day)} к счёту и бумаге.`);
      if (redemption) ambiguousRedemption = true;
      continue;
    }
    const repeated = keys.has(event.event_key);
    if (repeated) {
      gaps.add(`В детализации повторяется операция за ${dateLabel(day)}.`);
      if (redemption) ambiguousRedemption = true;
    }
    keys.add(event.event_key);
    if (trade) {
      // Missing fees can make a valid clean trade uncounted in the raw projection.
      if (
        !event.native_identity ||
        !event.quantity_delta ||
        /^-?0(?:\.0+)?$/.test(event.quantity_delta) ||
        event.quantity_delta.startsWith("-") !== (event.kind === "SELL") ||
        !/^\d+$/.test(event.native_trade_amount_kopecks ?? "")
      )
        continue;
      if (!repeated && trades.has(event.native_identity))
        gaps.add(`В детализации повторяется сделка за ${dateLabel(day)}.`);
      trades.add(event.native_identity);
      sides.add(event.kind);
      if (bond && event.accrued_interest_kopecks == null)
        gaps.add("Не во всех сделках указан НКД отдельной суммой.");
      continue;
    }
    for (const leg of legs) {
      if (!leg.ownership || owners.has(leg.ownership)) {
        gaps.add(
          `Не удалось однозначно связать зачисление за ${dateLabel(leg.date)} с одной операцией.`,
        );
        if (redemption || owners.get(leg.ownership) === "REDEMPTION") ambiguousRedemption = true;
      }
      owners.set(leg.ownership, event.kind);
      if (!redemption) continue;
      if (
        !event.counted ||
        leg.role !== "redemption" ||
        !/^-?\d+$/.test(leg.account_cash_kopecks)
      ) {
        gaps.add(`Не подтверждено погашение за ${dateLabel(leg.date)}.`);
        ambiguousRedemption = true;
      } else redeemed = (redeemed ?? 0n) + BigInt(leg.account_cash_kopecks);
    }
  }
  for (const [kind, label, part] of [
    ["BUY", "покупки", clean.buys],
    ["SELL", "продажи", clean.sells],
  ] as const) {
    if (comparable(part) && BigInt(part.value) !== 0n && !sides.has(kind))
      gaps.add(
        `В расчёте есть ${label} (${money(part.value)}), но в детализации нет подходящей сделки за период.`,
      );
  }
  const part = clean.redemption;
  if (!ambiguousRedemption && comparable(part)) {
    if (redeemed == null && BigInt(part.value) !== 0n)
      gaps.add(
        `В расчёте есть погашение (${money(part.value)}), но в детализации нет зачисления за период.`,
      );
    else if (redeemed != null && BigInt(part.value) !== redeemed)
      gaps.add(
        `Погашение по зачислениям (${money(String(redeemed))}) расходится с расчётом (${money(part.value)}).`,
      );
  }
  return [...gaps];
}

function payoutCheck({ detail, clean }: Account) {
  const credits = detail?.credited_payouts;
  if (!credits) return "Нет списка зачислений для сверки выплат.";
  if (new Set(credits.map((row) => row.event_key)).size !== credits.length)
    return "В списке зачислений повторяется одна и та же операция.";
  if (credits.some((row) => !/^-?\d+$/.test(row.net_payout_kopecks)))
    return "В списке зачислений есть выплата без суммы.";
  if (!clean) return null;
  const paid = { COUPON: 0n, DIVIDEND: 0n };
  for (const row of credits) {
    if (row.kind !== "COUPON" && row.kind !== "DIVIDEND") return "Вид зачисления не определён.";
    paid[row.kind] += BigInt(row.net_payout_kopecks);
  }
  const total = paid.COUPON + paid.DIVIDEND;
  if (comparable(clean.payouts) && total !== BigInt(clean.payouts.value))
    return `Зачисления в списке (${money(String(total))}) расходятся с выплатами в расчёте (${money(clean.payouts.value)}).`;
  for (const [label, part, amount] of [
    ["Купоны", clean.coupons, paid.COUPON],
    ["Дивиденды", clean.dividends, paid.DIVIDEND],
  ] as const) {
    if (comparable(part) && amount !== BigInt(part.value))
      return `${label} по зачислениям (${money(String(amount))}) расходятся с расчётом (${money(part.value)}).`;
  }
  return null;
}

function payoutEvidence({ detail, clean }: Account) {
  const missing = new Map<string, InstrumentEvent<string>>();
  const credits = detail?.credited_payouts;
  if (!detail || !credits) return { missing };
  // apply_clean_detail keys a credited leg as <event_key>/<index>. The credited
  // list also includes registration-based dividends with counted=false.
  const byKey = new Map(credits.map((row) => [row.event_key, row]));
  const seen = new Set<string>();
  let issue: string | undefined;
  for (const event of detail.analysis.events) {
    if (event.kind !== "COUPON" && event.kind !== "DIVIDEND") continue;
    if (event.isin && event.isin !== clean?.isin) continue;
    let linked = false;
    let unmatched = false;
    event.cash_legs.forEach((leg, index) => {
      const key = `${event.event_key}/${index}`;
      const row = byKey.get(key);
      if (!row) {
        if (leg.date > detail.period.start && leg.date <= detail.period.end) unmatched = true;
        return;
      }
      linked = true;
      if (seen.has(key) || !event.isin)
        issue = "Не удалось однозначно связать зачисление с операцией бумаги.";
      else if (event.kind !== row.kind)
        issue = `Вид выплаты за ${dateLabel(row.event_date)} не совпадает с операцией.`;
      else if (leg.date <= detail.period.start || leg.date > detail.period.end)
        issue = `Зачисление за ${dateLabel(leg.date)} выходит за границы периода.`;
      else if (leg.date !== row.event_date || leg.account_cash_kopecks !== row.net_payout_kopecks)
        issue = `Зачисление ${dateLabel(row.event_date)} (${money(row.net_payout_kopecks)}) не совпадает с операцией ${dateLabel(leg.date)} (${money(leg.account_cash_kopecks)}).`;
      seen.add(key);
    });
    if (!linked && !conflictingPayoutType(event)) missing.set(event.event_key, event);
    if (linked && unmatched) issue = "В списке зачислений есть только часть выплаты за период.";
  }
  if (seen.size !== byKey.size) issue = "Не для каждого зачисления найдена исходная операция.";
  return { missing, issue };
}

export function InstrumentResultCheck({ account, bond }: { account: Account; bond: boolean }) {
  const { clean, detail } = account;
  const counts = new Map<string, number>();
  for (const message of payoutExceptions(account))
    counts.set(message, (counts.get(message) ?? 0) + 1);
  const exceptions = [...counts].map(([message, count]) => (
    <p key={message}>
      {message}
      {count > 1 && ` Таких операций — ${count}.`}
    </p>
  ));
  if (!clean)
    return (
      <>
        <p>Нет составляющих для сверки по этому счёту.</p>
        {exceptions}
      </>
    );
  const {
    opening_value,
    closing_value,
    buys,
    sells,
    redemption,
    coupons,
    dividends,
    payouts,
    valuation_and_trades,
    pnl,
  } = clean;
  const checks = [
    [
      "стоимость и сделки",
      matches(valuation_and_trades, [closing_value, sells, redemption], [opening_value, buys]),
    ],
    ["купоны и дивиденды", matches(payouts, [coupons, dividends])],
    ["итог счёта", matches(pnl, [valuation_and_trades, payouts])],
  ] as const;
  const analysis = detail?.analysis;
  const coverage = analysis?.coverage;
  const closed = confirmedClosed(account);
  const quantity = analysis?.closing.quantity ?? (closed ? detail?.closing_quantity : null);
  const wrongQuantity =
    quantity != null &&
    detail?.closing_quantity != null &&
    compareDecimal(detail.closing_quantity, quantity) !== 0;
  const nkdConflict = [buys, sells, pnl].some(
    (p) =>
      p.assumptions.includes("source_nkd_conflict") ||
      p.reason_codes.includes("source_nkd_conflict"),
  );
  const { missing, issue } = payoutEvidence(account);
  const gaps = [
    account.proof_status !== "current" &&
      {
        absent: "Нет подтверждения всей истории счёта.",
        stale: "Подтверждение истории счёта устарело.",
        conflict: "Данные об истории счёта противоречат друг другу.",
      }[account.proof_status],
    account.valuation_date !== clean.closing_date && "Нет оценки на конец периода.",
    account.reason_codes.includes("source_account_identity_mapping_conflict") &&
      reasonCopy("source_account_identity_mapping_conflict", { surface: "returns" }).message,
    !detail && "Для сверки остатка и операций нет детализации из выписки.",
    detail &&
      !coverage?.events.complete &&
      (coverage?.events.reason_codes.includes("incomplete_source_coverage")
        ? reasonCopy("incomplete_source_coverage", { surface: "returns" }).message
        : "Есть неподтверждённые операции."),
    ...endpointGaps(account, quantity),
    coverage?.payouts.reason_codes.includes("pdf_xml_payout_mismatch")
      ? reasonCopy("pdf_xml_payout_mismatch", { surface: "returns" }).message
      : coverage && !coverage.payouts.complete && "Не все выплаты подтверждены.",
    wrongQuantity
      ? `В карточке другое количество — ${formatQuantity(detail.closing_quantity)}.`
      : detail &&
        (!closed || coverage?.quantity.reason_codes.includes("quantity_reconciliation_mismatch")) &&
        (!coverage?.quantity.complete || detail.closing_quantity == null || quantity == null) &&
        "Количество по операциям не сверено.",
    nkdConflict && reasonCopy("source_nkd_conflict", { surface: "returns" }).message,
    ...operationGaps(account, bond && !nkdConflict),
    detail && payoutCheck(account),
    issue,
  ].filter(Boolean);
  const parts = [
    ["Стоимость в конце", closing_value],
    ["В начале", opening_value],
    ["Покупки", buys],
    ["Продажи", sells],
    ["Погашение", redemption],
    ["Купоны", coupons],
    ["Дивиденды", dividends],
  ] as const;
  const discrepancies = checks.filter(([, value]) => value === false).map(([label]) => label);
  const incomplete = checks.some(([, value]) => value == null);
  const estimated = [pnl, payouts, valuation_and_trades, ...parts.map(([, part]) => part)].some(
    (p) => p.status !== "supported" || p.assumptions.length || p.reason_codes.length,
  );
  const result = [
    discrepancies.length > 0 && `Расхождение в расчёте — ${discrepancies.join(", ")}.`,
    incomplete && "Для сверки итога не хватает данных.",
    ...gaps,
  ].filter(Boolean);
  if (
    !result.length &&
    !missing.size &&
    !exceptions.length &&
    account.included &&
    !account.reason_codes.length
  )
    result.push(
      estimated
        ? "Расчёт за период содержит допущения."
        : "Итог и его составляющие за период сходятся до копейки.",
    );
  return (
    <>
      <dl className={styles.check}>
        {parts.map(([label, part]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>
              {money(part.value)}
              {part.status === "partial" && " · частично"}
              {part.status === "provisional" && " · оценка"}
            </dd>
          </div>
        ))}
      </dl>
      {!!result.length && <p>{result.join(" ")}</p>}
      {analysis && (
        <p>
          Остаток на {dateLabel(analysis.closing.date)} —{" "}
          {quantity == null ? "неизвестен." : `${formatQuantity(quantity)} шт.`}{" "}
          {analysis.history_complete_since_acquisition
            ? "Есть история с первой покупки."
            : "Не подтверждена история с первой покупки."}
        </p>
      )}
      {exceptions}
      {[...missing.values()].map((e) => (
        <p key={e.event_key}>
          {e.isin ? "По бумаге" : "По счёту без привязки к бумаге"} в выписке есть{" "}
          {e.kind === "COUPON" ? "купон" : "дивиденд"} {e.event_date && dateLabel(e.event_date)} ·{" "}
          {money(e.net_payout_kopecks)}. В списке зачислений бумаги его нет.
        </p>
      ))}
    </>
  );
}
