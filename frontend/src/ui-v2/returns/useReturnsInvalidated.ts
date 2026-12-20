import { matchQuery, type QueryKey, useQueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

/** Invalidation can happen without a refetch; retire saved figures immediately. */
export function useReturnsInvalidated(queryKey: QueryKey) {
  const client = useQueryClient();
  return useSyncExternalStore(
    (changed) =>
      client.getQueryCache().subscribe((event) => {
        // Mounting an unrelated query (e.g. the gold editor) can notify during render.
        if (
          (event.type === "updated" || event.type === "removed") &&
          matchQuery({ queryKey, exact: true }, event.query)
        )
          changed();
      }),
    () => client.getQueryState(queryKey)?.isInvalidated ?? false,
  );
}
