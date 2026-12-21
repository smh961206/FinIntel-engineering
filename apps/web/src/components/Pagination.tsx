import { Button } from "./ui/button";

interface PaginationProps {
  sticky?: boolean;
  page: number;
  count: number;
  more?: boolean;
  busy?: boolean;
  loading?: boolean;
  failed?: boolean;
  previous: () => void;
  next: () => void | Promise<void>;
}

export function Pagination({
  sticky,
  page,
  count,
  more,
  busy,
  loading,
  failed,
  previous,
  next,
}: PaginationProps) {
  if (count <= 1 && !more) return null;
  return (
    <nav
      aria-label="分页"
      data-list-pagination={sticky || undefined}
      className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-3 text-xs text-secondary sm:px-5"
    >
      <span aria-live="polite">
        第 {page + 1} 页 / {count}
        {more ? "+" : ""} 页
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
          disabled={busy || (page + 1 >= count && !more)}
          loading={!!loading}
          loadingLabel="加载中"
          onClick={() => void next()}
        >
          {failed && page + 1 >= count ? "重试加载" : "下一页"}
        </Button>
      </div>
    </nav>
  );
}
