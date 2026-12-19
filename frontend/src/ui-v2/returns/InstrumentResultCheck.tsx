import { formatQuantity } from "../../lib/format";
import { reasonCopy } from "../../lib/reasonCopy";
import { money } from "../SourceInstrumentDetail";
import type { CleanInstrument, InstrumentCard } from "./cards";
import styles from "./InstrumentCard.module.css";
import { compareDecimal, dateLabel } from "./model";

type Account = InstrumentCard["accounts"][number];
type Part = CleanInstrument["pnl"];

// Compare the supplied amounts only. No reconstructed cash flows or replacement result.
function matches(total: Part, added: Part[], deducted: Part[] = []) {
  const values = [total, ...added, ...deducted];
  if (
    values.some(
      (p) =>
        p.value === null ||
        !/^-?\d+$/.test(p.value) ||
        p.status === "partial" ||
        p.status === "unavailable",
    )
  )
    return null;
  const sum = (parts: Part[]) => parts.reduce((n, part) => n + BigInt(part.value as string), 0n);
  return sum([total, ...deducted]) === sum(added);
}

function payoutCheck({ detail, clean }: Account) {
  const credits = detail?.credited_payouts;
  const amount = clean?.payouts.value;
  if (!credits) return "Нет списка зачислений для сверки выплат.";
  if (new Set(credits.map((row) => row.event_key)).size !== credits.length)
    return "В списке зачислений повторяется одна и та же операция.";
  if (credits.some((row) => !/^-?\d+$/.test(row.net_payout_kopecks)))
    return "В списке зачислений есть выплата без суммы.";
  if (amount == null || !/^-?\d+$/.test(amount)) return null;
  const paid = credits.reduce((n, row) => n + BigInt(row.net_payout_kopecks), 0n);
  if (paid !== BigInt(amount))
    return `Зачисления в списке (${money(String(paid))}) расходятся с выплатами в расчёте (${money(amount)}).`;
  return null;
}

export function InstrumentResultCheck({ account, bond }: { account: Account; bond: boolean }) {
  const { clean, detail } = account;
  if (!clean) return <p>Нет составляющих для сверки по этому счёту.</p>;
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
  const quantity = analysis?.closing.quantity;
  const wrongQuantity =
    quantity != null &&
    detail?.closing_quantity != null &&
    compareDecimal(detail.closing_quantity, quantity) !== 0;
  const nkdConflict = [buys, sells, pnl].some(
    (p) =>
      p.assumptions.includes("source_nkd_conflict") ||
      p.reason_codes.includes("source_nkd_conflict"),
  );
  const missingNkd =
    bond &&
    analysis?.events.some(
      (e) =>
        e.isin === clean.isin &&
        (e.kind === "BUY" || e.kind === "SELL") &&
        e.accrued_interest_kopecks == null,
    );
  const credits = detail?.credited_payouts;
  // apply_clean_detail keys a credited leg as <event_key>/<index>. A raw event
  // can be uncounted while its registration-based payment is credited.
  const credited = new Set(credits?.map((row) => row.event_key));
  const missing =
    credits &&
    analysis?.events.filter(
      (e) =>
        (e.kind === "COUPON" || e.kind === "DIVIDEND") &&
        (e.isin === clean.isin || !e.isin) &&
        !credited.has(e.event_key) &&
        !e.cash_legs.some((_, i) => credited.has(`${e.event_key}/${i}`)),
    );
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
    coverage &&
      (!coverage.endpoints.complete || !coverage.valuation.complete) &&
      "Не подтверждена стоимость на границах периода.",
    coverage && !coverage.payouts.complete && "Не все выплаты подтверждены.",
    wrongQuantity
      ? `В карточке другое количество — ${formatQuantity(detail.closing_quantity)}.`
      : detail &&
        (!coverage?.quantity.complete || detail.closing_quantity == null || quantity == null) &&
        "Количество по операциям не сверено.",
    nkdConflict
      ? reasonCopy("source_nkd_conflict", { surface: "returns" }).message
      : missingNkd && "Не во всех сделках указан НКД отдельной суммой.",
    detail && payoutCheck(account),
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
  if (!result.length && !missing?.length && account.included && !account.reason_codes.length)
    result.push(
      estimated ? "Расчёт за период содержит допущения." : "Суммы за период сходятся до копейки.",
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
          На {dateLabel(analysis.closing.date)} в выписке{" "}
          {quantity == null ? "нет количества." : `${formatQuantity(quantity)} шт.`}{" "}
          {analysis.history_complete_since_acquisition
            ? "Есть история с первой покупки."
            : "Не подтверждена история с первой покупки."}
        </p>
      )}
      {missing?.map((e) => (
        <p key={e.event_key}>
          {e.isin ? "По бумаге" : "По счёту без привязки к бумаге"} в выписке есть{" "}
          {e.kind === "COUPON" ? "купон" : "дивиденд"} {e.event_date && dateLabel(e.event_date)} ·{" "}
          {money(e.net_payout_kopecks)}. В списке зачислений бумаги его нет.
        </p>
      ))}
    </>
  );
}
