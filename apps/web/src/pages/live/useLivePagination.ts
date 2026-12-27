import { useCallback, useLayoutEffect, useRef } from "react";
import { cursorPagination } from "../../lib/usePagination";
import { useTabState } from "../../stores/tabState";
import type { useLiveSessions } from "../useLiveSessions";
import { rangeSnapshots } from "./overviewRange";

interface SavedPage {
  source?: string;
  scope: string;
  page: number;
}

function useLivePageIndex(key: string, scope: string, source: string | undefined) {
  const [saved, setSaved] = useTabState<SavedPage | SavedPage[] | null>(key, null);
  const snapshots = rangeSnapshots(saved, source);
  // 旧版单份页码的 scope 已包含范围地址，只有完整匹配时可用。
  const previous = snapshots.current ?? rangeSnapshots(saved, undefined).current;
  const target =
    previous?.scope === scope && Number.isSafeInteger(previous.page) && previous.page > 0
      ? previous.page
      : 0;
  const current = useRef(scope);
  const go = useCallback(
    (page: number) => {
      if (current.current !== scope) return;
      setSaved((state) =>
        source ? rangeSnapshots(state, source).save({ source, scope, page }) : { scope, page },
      );
    },
    [scope, source, setSaved],
  );
  useLayoutEffect(() => {
    current.current = scope;
    if (previous && previous.source === source && previous.scope !== scope) go(0);
    else if (previous && !previous.source && source && previous.scope === scope) go(target);
    return () => {
      current.current = "";
    };
  }, [scope, source, previous, go, target]);

  return { page: target, go };
}

// 总览、来自总览的各个范围和普通目录各自恢复页码。只记目标页，游标始终取自当前查询。
export function useLivePagination(
  key: string,
  scope: string,
  query: ReturnType<typeof useLiveSessions>,
  { source, ready }: { source?: string | undefined; ready: boolean },
) {
  const index = useLivePageIndex(key, scope, source);
  const { go } = index;
  const pagination = cursorPagination(query, index);
  const { page } = pagination;
  const restoring = page < index.page && !query.isPlaceholderData;
  // 占位数据来自上一次查询。用户已开始滚动时也不应等新数据返回再改变页码。
  const pending = restoring || (index.page > 0 && query.isPlaceholderData);
  const next = query.data?.pages.at(-1)?.next_cursor;
  const repeated =
    !!next && query.data?.pageParams.includes(next) && page === query.data.pages.length - 1;
  const exhausted = !!query.data && (!next || !pagination.controls.canNext);
  const limit = (query.data?.pages.length ?? 0) >= 10;
  const blocked = repeated || exhausted || limit;
  useLayoutEffect(() => {
    if (!pending) return;
    // 正在读取的页可以留在缓存，不能在用户开始操作后接管位置。
    const stop = () => go(page);
    const events = ["wheel", "keydown", "pointerdown", "touchstart"];
    for (const event of events) window.addEventListener(event, stop, true);
    return () => {
      for (const event of events) window.removeEventListener(event, stop, true);
    };
  }, [pending, page, go]);

  useLayoutEffect(() => {
    if (!restoring || !ready || !next || blocked || !query.isSuccess || query.isFetching) return;
    void query.fetchNextPage({ cancelRefetch: false });
  }, [restoring, ready, next, blocked, query]);

  const hint =
    !restoring || !ready || query.isError || !query.data
      ? ""
      : blocked
        ? "原页暂时无法定位，已显示当前能读取的最后一页。"
        : "正在恢复之前的页码…";
  if (repeated)
    return {
      ...pagination,
      controls: { ...pagination.controls, canNext: false },
      hint: "原页暂时无法定位，后续分页重复，请稍后重新读取。",
    };
  return { ...pagination, hint };
}
