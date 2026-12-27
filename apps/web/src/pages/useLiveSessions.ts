import { useMemo } from "react";
import { keepPreviousData, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { listLive, type LiveListFilters } from "../api/live";
import type { ApiSchemas } from "../api/client";
import type { useLiveMonitors } from "./useLiveMonitors";

export function useLiveSessions(filters: LiveListFilters = {}, { enabled = true } = {}) {
  const params = { limit: 25, ...filters };
  return useInfiniteQuery({
    queryKey: ["live", "list", params],
    enabled,
    placeholderData: keepPreviousData,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listLive(pageParam, signal, params),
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

// ACTIVE 也包含疑似下播和收尾。读完所有活动页再判断唯一性，避免历史翻页和关键词干扰。
async function listActivePages(signal: AbortSignal) {
  const pages: ApiSchemas["LiveSessionPage"][] = [];
  const seen = new Set<string>();
  let cursor: string | null = null;
  for (;;) {
    const page = await listLive(cursor, signal, { state: "ACTIVE", limit: 100 });
    pages.push(page);
    if (!page.next_cursor) return pages;
    if (seen.has(page.next_cursor) || pages.length >= 10)
      throw new Error("未能核对完整的在播场次，请重试。");
    cursor = page.next_cursor;
    seen.add(cursor);
  }
}

export function useActiveLiveSessions(
  monitors: ReturnType<typeof useLiveMonitors>,
  visible = true,
) {
  const accounts =
    monitors.isSuccess && !monitors.isPaused && visible
      ? monitors.data
          .filter((m) => m.state === "LIVE")
          .map((m) => m.account_id)
          .sort()
      : [];
  const query = useQuery({
    queryKey: ["live", "list", "broadcasting", accounts],
    queryFn: ({ signal }) => listActivePages(signal),
    enabled: accounts.length > 0,
    staleTime: 0,
    retry: false,
    refetchInterval: 10000,
  });
  // 切换账号、重新进入或刷新失败时，旧场次不能继续提供直达链接。
  const pages =
    accounts.length && query.isSuccess && query.isFetchedAfterMount && !query.isPaused
      ? query.data
      : undefined;
  const active = useMemo(
    () => activeSessionsByAccount(monitors.data ?? [], pages ?? []),
    [monitors.data, pages],
  );
  return { active, query };
}

/** 只关联已确认的开播账号与唯一有效场次，不凭博主、平台或昵称猜测缺失的账号。 */
export function activeSessionsByAccount(
  monitors: readonly ApiSchemas["LiveMonitor"][],
  pages: readonly ApiSchemas["LiveSessionPage"][],
) {
  const matches = new Map<string, ApiSchemas["LiveSession"]>();
  const ambiguous = new Set<string>();
  const accounts = new Map(monitors.map((m) => [m.account_id, m]));
  for (const row of liveSessionRows(pages)) {
    if (row.session_state !== "ACTIVE" || row.ended_at || row.platform_state !== "LIVE") continue;
    const monitor = row.avatar_account_id ? accounts.get(row.avatar_account_id) : undefined;
    if (
      monitor?.state !== "LIVE" ||
      monitor.creator_id !== row.creator_id ||
      monitor.platform !== row.platform
    )
      continue;
    const account = monitor.account_id;
    if (matches.has(account)) ambiguous.add(account);
    matches.set(account, row);
  }
  for (const account of ambiguous) matches.delete(account);
  return matches;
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
