import type { CashFlowLadder, CashFlowLadderMonth } from "../api/types";
import { fromKopecks, rub, toKopecks } from "../lib/money";

export const noDepositSnapshots = "Нет снимков вкладов. Оценка процентов недоступна.";
export const interestNote =
  "Проценты с датой входят в выплаты по датам. Оценка по вкладам может включать те же проценты, поэтому суммы показаны отдельно.";

export function hasDepositSnapshots(ladder: CashFlowLadder | null | undefined) {
  const estimates = ladder?.upcoming_30_days.deposit_estimates;
  if (estimates) return estimates.length > 0;
  // An older response can only prove the presence of deposits with a non-zero estimate.
  return (
    !!ladder &&
    (ladder.months.some((row) => toKopecks(row.deposit_interest.amount) !== 0n) ||
      toKopecks(ladder.upcoming_30_days.deposit_interest_estimate?.amount ?? "0") !== 0n)
  );
}

export function hasDatedInterest(month: Pick<CashFlowLadderMonth, "items">) {
  return month.items.some(
    (row) => row.component === "deposit_interest" || row.flow_type === "interest",
  );
}

// The server's monthly forecast substitutes the deposit estimate for all dated
// interest. For the dates series use only calendar events, excluding principal.
export function datedMonthlyIncome(month: Pick<CashFlowLadderMonth, "items">) {
  return rub(
    fromKopecks(
      month.items.reduce(
        (total, item) =>
          item.component === "redemption_principal" || item.flow_type === "redemption"
            ? total
            : total + toKopecks(item.expected_net_amount.amount),
        0n,
      ),
    ),
  );
}
