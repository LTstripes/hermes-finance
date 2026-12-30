import type { QueryClient } from "@tanstack/react-query";
import { ApiClientError, apiRequest } from "./client";

type Part = "monthly" | "holdings" | "detail";
type Pair = Partial<Record<Part, unknown>>;
type Read = {
  part: Part;
  signal: AbortSignal;
  path: string;
  month?: number;
  pair?: Promise<Pair>;
};

// Match only two reads actually requested in the same turn. No waiting for
// detail, timer, prefetch, shared data cache or manual writes to QueryClient.
const pending = new WeakMap<QueryClient, Read>();

function compatible(a: Read, b: Read) {
  if (a.signal.aborted || b.signal.aborted) return false;
  const [chart, companion] = a.part === "monthly" ? [a, b] : [b, a];
  return (
    chart.part === "monthly" &&
    (companion.part === "holdings" ||
      (companion.part === "detail" && chart.month != null && companion.month === chart.month))
  );
}

async function together(a: Read, b: Read) {
  const request = new AbortController();
  const cancel = () => {
    if (a.signal.aborted && b.signal.aborted) request.abort();
  };
  a.signal.addEventListener("abort", cancel);
  b.signal.addEventListener("abort", cancel);
  try {
    const [chart, companion] = a.part === "monthly" ? [a, b] : [b, a];
    const join =
      companion.part === "detail" ? "detail_month_id=" + companion.month : "include_holdings=true";
    return await apiRequest<Pair>(chart.path + "&" + join, {
      signal: request.signal,
    });
  } finally {
    a.signal.removeEventListener("abort", cancel);
    b.signal.removeEventListener("abort", cancel);
  }
}

export async function readInvestmentPart<T>(
  client: QueryClient,
  part: Part,
  path: string,
  signal: AbortSignal,
  month?: number,
): Promise<T> {
  const read: Read = { part, path, signal, month };
  const other = pending.get(client);
  signal.throwIfAborted();
  if (other && compatible(read, other)) {
    pending.delete(client);
    read.pair = other.pair = together(other, read);
  } else {
    pending.set(client, read);
    await Promise.resolve();
    if (pending.get(client) === read) pending.delete(client);
  }
  if (read.pair) {
    try {
      const data = await read.pair;
      signal.throwIfAborted();
      return data[part] as T;
    } catch (error) {
      // A bad selection or a server without the paired API must not hide
      // a valid block. Fall back only for the still-needed parts.
      if (
        !(error instanceof ApiClientError) ||
        !(error.status >= 500 || [404, 422].includes(error.status))
      )
        throw error;
    }
  }
  signal.throwIfAborted();
  return apiRequest<T>(path, { signal });
}
