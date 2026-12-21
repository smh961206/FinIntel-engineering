import { useEffect, useRef } from "react";
import { useTabState } from "../stores/tabState";

interface RemotePages {
  hasNextPage: boolean;
  isFetching: boolean;
  isFetchingNextPage: boolean;
  isFetchNextPageError: boolean;
  fetchNextPage: () => Promise<{ isSuccess: boolean }>;
}

function usePageIndex(key: string, scope: string, count: number) {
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
    controls: { page, count, previous: () => go(page - 1), next: () => go(page + 1) },
  };
}

export function useCursorPagination(key: string, scope: string, count: number, query: RemotePages) {
  const { page, go } = usePageIndex(key, scope, count);
  return {
    page,
    controls: {
      page,
      count: Math.max(1, count),
      more: query.hasNextPage,
      busy: query.isFetching,
      loading: query.isFetchingNextPage,
      failed: query.isFetchNextPageError,
      previous: () => go(page - 1),
      next: async () => {
        if (page + 1 < count) go(page + 1);
        else if ((await query.fetchNextPage()).isSuccess) go(page + 1);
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
