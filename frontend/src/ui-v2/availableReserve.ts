import type { SavingsAtDate } from "../api/incomeRoutes";

/** The same confirmed, immediately accessible reserve in Income and Portfolio. */
export function availableReserve(data?: SavingsAtDate) {
  let known = 0n;
  let partial = false;
  const items: { depositId?: number; accountId?: number; amount: bigint; obligation: boolean }[] =
    [];
  for (const row of data?.records ?? []) {
    if (row.purpose === "unknown" || row.access === "unknown") {
      partial = true;
      continue;
    }
    if (row.access !== "immediate" || !["obligation", "liquid_reserve"].includes(row.purpose))
      continue;
    const obligation = row.purpose === "obligation";
    const free = obligation ? row.free_after_obligation_kopecks : row.balance_kopecks;
    if (
      free == null ||
      !(typeof free === "string" ? /^\d+$/.test(free) : Number.isSafeInteger(free))
    ) {
      partial = true;
      continue;
    }
    const amount = BigInt(free);
    known += amount;
    items.push({ depositId: row.deposit_id, accountId: row.account_id, amount, obligation });
  }
  const missing = !data?.as_of || !data.records.length || (partial && !items.length);
  return { known: missing ? null : known, partial, items };
}
