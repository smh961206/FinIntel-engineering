import { useInfiniteQuery } from "@tanstack/react-query";
import { listLive } from "../api/live";
import type { ApiSchemas } from "../api/client";

export function useLiveSessions() {
  return useInfiniteQuery({
    queryKey: ["live", "list"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listLive(pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
    refetchInterval: ({ state }) =>
      state.data?.pages.some((page) =>
        page.items.some((item) => item.recording_state === "RECORDING"),
      )
        ? 10000
        : 30000,
  });
}

export function liveSessionRows(pages: readonly ApiSchemas["LiveSessionPage"][]) {
  const byId = new Map<string, ApiSchemas["LiveSession"]>();
  for (const page of pages) {
    for (const row of page.items) {
      const existing = byId.get(row.id);
      if (!existing || existing.revision < row.revision) byId.set(row.id, row);
    }
  }
  return [...byId.values()];
}
