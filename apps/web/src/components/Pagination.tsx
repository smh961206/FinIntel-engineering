import { Button } from "./ui/button";

interface PaginationProps {
  sticky?: boolean;
  flush?: boolean;
  page: number;
  count: number | undefined;
  total: number | undefined;
  canNext?: boolean;
  busy?: boolean;
  loading?: boolean;
  failed?: boolean;
  previous: () => void;
  next: () => void | Promise<void>;
}

export function Pagination({
  sticky,
  flush = false,
  page,
  count,
  total,
  canNext = count !== undefined && page + 1 < count,
  busy,
  loading,
  failed,
  previous,
  next,
}: PaginationProps) {
  if (page === 0 && !canNext && (count ?? 1) <= 1) return null;
  return (
    <nav
      aria-label="分页"
      data-list-pagination={sticky || undefined}
      className={`flex flex-wrap items-center justify-between gap-2 border-t border-border py-3 text-xs tabular-nums text-secondary ${flush ? "px-0" : "px-4"}`}
    >
      <span aria-live="polite">
        {total != null && <span className="hidden sm:inline">共 {total} 条 · </span>}第 {page + 1}
        {count != null && ` / ${count}`} 页
      </span>
      {failed && (
        <span role="alert" className="text-danger">
          下一页加载失败
        </span>
      )}
      <div className="flex items-center gap-2">
        <Button size="compact" disabled={page === 0 || loading} onClick={previous}>
          上一页
        </Button>
        <Button
          size="compact"
          disabled={busy || !canNext}
          loading={!!loading}
          loadingLabel="加载中"
          onClick={() => void next()}
        >
          {failed ? "重试加载" : "下一页"}
        </Button>
      </div>
    </nav>
  );
}
