import type { SavingsAtDate } from "../api/incomeRoutes";

export type SavingRecord = SavingsAtDate["records"][number];

export function savedKopecks(value: string | number | null | undefined) {
  if (
    value == null ||
    !(typeof value === "string" ? /^\d+$/.test(value) : Number.isSafeInteger(value))
  )
    return null;
  return BigInt(value);
}

/** The same confirmed, immediately accessible reserve in Income and Portfolio. */
export function availableReserve(data?: SavingsAtDate) {
  let known = 0n;
  let partial = false;
  const items: { row: SavingRecord; amount: bigint; obligation: boolean }[] = [];
  const excluded: SavingRecord[] = [];
  for (const row of data?.records ?? []) {
    if (row.purpose === "unknown" || row.access === "unknown") {
      partial = true;
      excluded.push(row);
      continue;
    }
    if (row.access !== "immediate" || !["obligation", "liquid_reserve"].includes(row.purpose)) {
      excluded.push(row);
      continue;
    }
    const obligation = row.purpose === "obligation";
    const amount = savedKopecks(
      obligation ? row.free_after_obligation_kopecks : row.balance_kopecks,
    );
    if (amount === null) {
      partial = true;
      excluded.push(row);
      continue;
    }
    known += amount;
    items.push({ row, amount, obligation });
  }
  const missing = !data?.as_of || !data.records.length || (partial && !items.length);
  return { known: missing ? null : known, partial, items, excluded };
}
