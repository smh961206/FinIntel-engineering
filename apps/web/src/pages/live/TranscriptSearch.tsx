import { useEffect, useEffectEvent, useRef, useState } from "react";
import { Button } from "../../components/ui/button";
import { InlineLoading } from "../../components/ui/skeleton";
import { cn } from "../../lib/utils";

export interface TranscriptPagination {
  cursor: string | null;
  count: number;
  busy: boolean;
  loadingMore?: boolean;
  failed: boolean;
  load: () => void;
}

// 与阅读、查找引用共用同一个分页缓存。每次只发一页，下一页由最新快照决定。
export function TranscriptSearchProgress({
  pagination,
  active,
  hasMatches,
}: {
  pagination: TranscriptPagination;
  active: boolean;
  hasMatches: boolean;
}) {
  const [paused, setPaused] = useState(false);
  const started = useRef(false);
  const { cursor, busy, failed } = pagination;
  const requestPage = useEffectEvent(() => {
    if (!active || paused || busy || failed || !cursor) return;
    started.current = true;
    pagination.load();
  });

  useEffect(() => {
    if (!active || paused || busy || failed || !cursor) return;
    // 输入时本地结果即时可见，等关键词稳定再补载。切换页签或清空时取消待发请求。
    const timer = window.setTimeout(requestPage, started.current ? 0 : 300);
    return () => window.clearTimeout(timer);
  }, [active, paused, busy, failed, cursor]);

  return (
    <div
      className={cn(
        "flex items-center gap-2 px-4 text-xs text-muted",
        hasMatches ? "justify-between" : "min-h-32 flex-1 flex-col justify-center",
      )}
    >
      {failed ? (
        <span role="status">整场搜索未完成</span>
      ) : (
        <>
          {paused ? (
            <span role="status">已暂停，结果仅包含已加载的逐字稿</span>
          ) : (
            <InlineLoading className="text-xs" label="正在搜索整场逐字稿" />
          )}
          <Button
            size="compact"
            variant="ghost"
            className="text-accent"
            onClick={() => setPaused(!paused)}
          >
            {paused ? "继续搜索" : "暂停搜索"}
          </Button>
        </>
      )}
    </div>
  );
}
