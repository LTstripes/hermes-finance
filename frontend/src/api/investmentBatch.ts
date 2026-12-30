import type { QueryClient } from "@tanstack/react-query";
import { ApiClientError, apiRequest } from "./client";

type Part = "monthly" | "holdings";
type Pair = Record<Part, unknown>;
type Read = {
  part: Part;
  signal: AbortSignal;
  path: string;
  pair?: Promise<Pair>;
};

// Match only two reads actually requested in the same turn. No waiting for
// detail, timer, prefetch, shared data cache or manual writes to QueryClient.
const pending = new WeakMap<QueryClient, Read>();

async function together(a: Read, b: Read) {
  const request = new AbortController();
  const cancel = () => {
    if (a.signal.aborted && b.signal.aborted) request.abort();
  };
  a.signal.addEventListener("abort", cancel);
  b.signal.addEventListener("abort", cancel);
  try {
    const chart = a.part === "monthly" ? a : b;
    return await apiRequest<Pair>(chart.path + "&include_holdings=true", {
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
): Promise<T> {
  const read: Read = { part, path, signal };
  const other = pending.get(client);
  signal.throwIfAborted();
  if (other && other.part !== part && !other.signal.aborted) {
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
      // A chart selection error must not hide valid holdings. If a reader
      // failed on the server, recover each still-needed block independently.
      if (
        !(error instanceof ApiClientError) ||
        !(error.status >= 500 || (part === "holdings" && [404, 422].includes(error.status)))
      )
        throw error;
    }
  }
  signal.throwIfAborted();
  return apiRequest<T>(path, { signal });
}
