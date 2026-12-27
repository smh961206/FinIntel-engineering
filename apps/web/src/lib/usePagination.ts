import { useEffect, useRef } from "react";
import { useTabState } from "../stores/tabState";

interface RemotePages {
  data: { pages: readonly { total_count: number }[] } | undefined;
  hasNextPage: boolean;
  isFetching: boolean;
  isFetchingNextPage: boolean;
  isFetchNextPageError: boolean;
  fetchNextPage: () => Promise<{ isSuccess: boolean }>;
}

function usePageIndex(key: string, scope: string, count = Infinity) {
  const [saved, setSaved] = useTabState(key, { scope, page: 0 });
  const page = saved.scope === scope ? Math.min(saved.page, Math.max(0, count - 1)) : 0;
  const currentScope = useRef(scope);
  useEffect(() => {
    currentScope.current = scope;
    if (saved.scope !== scope) setSaved({ scope, page: 0 });
  }, [scope, saved.scope, setSaved]);
  return {
    page,
    go: (next: number) => {
      if (scope === currentScope.current) setSaved({ scope, page: next });
    },
  };
}

export function usePagination<T>(items: readonly T[], key: string, scope = "", size = 25) {
  const count = Math.max(1, Math.ceil(items.length / size));
  const { page, go } = usePageIndex(key, scope, count);
  return {
    items: items.slice(page * size, (page + 1) * size),
    controls: {
      page,
      count,
      total: items.length,
      previous: () => go(page - 1),
      next: () => go(page + 1),
    },
  };
}

export function useCursorPagination(key: string, scope: string, query: RemotePages, size = 25) {
  return cursorPagination(query, usePageIndex(key, scope), size);
}

export function cursorPagination(
  query: RemotePages,
  index: { page: number; go: (page: number) => void },
  size = 25,
) {
  const pages = query.data?.pages;
  const loaded = pages?.length ?? 0;
  const total = pages?.at(-1)?.total_count;
  // 总页数用于展示；只有已取回的页可以直接切换，后续页仍通过游标获取。
  const count = total == null ? undefined : Math.ceil(total / size);
  const available = Math.min(loaded, count ?? loaded);
  const page = Math.min(index.page, Math.max(0, available - 1));
  const { go } = index;
  const cached = page + 1 < available;
  const canNext = cached || (query.hasNextPage && (count == null || page + 1 < count));
  return {
    page,
    goToLoadedPage: (index: number) => {
      if (Number.isSafeInteger(index) && index >= 0 && index < available) go(index);
    },
    controls: {
      page,
      count,
      total,
      canNext,
      busy: query.isFetching,
      loading: query.isFetchingNextPage,
      failed: !cached && query.isFetchNextPageError,
      previous: () => go(page - 1),
      next: async () => {
        if (!canNext || query.isFetching) return;
        if (cached || (await query.fetchNextPage()).isSuccess) go(page + 1);
      },
    },
  };
}

/** 在游标重叠时沿用首次出现的页位置，展示最后读取到的记录。 */
export function cursorPageItems<T extends { id: string }>(
  pages: readonly { items: T[] }[],
  index: number,
) {
  const previous = new Set(pages.slice(0, index).flatMap((page) => page.items.map(({ id }) => id)));
  const current = new Set(pages[index]?.items.map(({ id }) => id));
  const records = new Map(
    pages.flatMap((page) => page.items.map((item) => [item.id, item] as const)),
  );
  return [...records.values()].filter(({ id }) => current.has(id) && !previous.has(id));
}
