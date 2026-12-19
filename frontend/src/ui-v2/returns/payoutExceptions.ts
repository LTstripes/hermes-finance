import type { InstrumentEvent } from "../../api/sourceReturns";
import { money } from "../SourceInstrumentDetail";
import type { InstrumentCard } from "./cards";
import { dateLabel, validDate } from "./model";

export function conflictingPayoutType(event: InstrumentEvent<string>) {
  return (
    (event.kind === "COUPON" || event.kind === "DIVIDEND") &&
    event.reason_codes.some(
      (code) =>
        code === "payout_classification_conflict" || code === "overlap_flow_choice_conflict",
    )
  );
}

export function payoutExceptions(account: InstrumentCard["accounts"][number]): string[] {
  const { detail, scope, period } = account;
  if (!detail || !period || detail.scope !== scope) return [];
  const messages = new Map<string, string>();
  for (const event of detail.analysis.events) {
    const { event_key, event_date: date, reason_codes: reasons, cash_legs } = event;
    const unresolved =
      event.kind === "UNRESOLVED" && reasons.includes("payout_classification_conflict");
    if (
      (!unresolved && !conflictingPayoutType(event)) ||
      `source:${event.native_source_account}` !== scope ||
      (event.isin && event.isin !== detail.isin) ||
      (event.effective_isin && event.effective_isin !== detail.isin) ||
      !date ||
      !validDate(date) ||
      date <= period.start ||
      date > period.end
    )
      continue;

    // The server marks even a confirmed UNKNOWN choice current=false.
    const conflict = reasons.some((code) =>
      [
        "overlap_flow_choice_conflict",
        "overlap_money_occurrence_missing",
        "source_payout_evidence_conflict",
      ].includes(code),
    );
    const manual =
      unresolved &&
      event.classification === "unknown" &&
      event.classification_origin === "user_choice" &&
      event.classification_status === "confirmed";
    const decision =
      unresolved && (conflict || event.classification !== "unknown")
        ? "Сведения об операции расходятся"
        : manual
          ? "При разборе операции выбрано «Не принимать»"
          : "Вид операции не подтверждён";
    const [leg] = cash_legs;
    const amount =
      cash_legs.length === 1 && leg.date === date && leg.ownership === event_key
        ? money(leg.account_cash_kopecks)
        : "сумма не подтверждена";
    const message = `Возможная выплата по счёту ${dateLabel(date)} · ${amount}. ${decision}.`;
    const previous = messages.get(event_key);
    messages.set(
      event_key,
      previous && previous !== message
        ? "Сведения об одной возможной выплате по счёту расходятся."
        : message,
    );
  }
  return [...messages.values()];
}
