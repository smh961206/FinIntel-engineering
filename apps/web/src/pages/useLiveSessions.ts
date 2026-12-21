import { useInfiniteQuery } from "@tanstack/react-query";
import { listLive, type LiveListFilters } from "../api/live";
import type { ApiSchemas } from "../api/client";

export function useLiveSessions(filters: LiveListFilters = {}) {
  const q = filters.q?.trim() ?? "";
  const from = filters.from ?? "";
  const to = filters.to ?? "";
  const limit = filters.limit ?? 25;
  return useInfiniteQuery({
    queryKey: ["live", "list", { q, from, to, limit }],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listLive(pageParam, signal, {
        limit,
        ...(q ? { q } : {}),
        ...(from ? { from } : {}),
        ...(to ? { to } : {}),
      }),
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

/** 重叠的游标页保留首次出现的位置，同时显示最新记录版本。 */
export function liveSessionPageRows(
  pages: readonly ApiSchemas["LiveSessionPage"][],
  index: number,
) {
  const previous = new Set(pages.slice(0, index).flatMap((page) => page.items.map(({ id }) => id)));
  const current = new Set(pages[index]?.items.map(({ id }) => id));
  return liveSessionRows(pages).filter(({ id }) => current.has(id) && !previous.has(id));
}
