import { Check, Clock3 } from "lucide-react";
import { useId, useLayoutEffect, useRef } from "react";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { Spinner } from "../../components/ui/skeleton";
import { cn } from "../../lib/utils";
import {
  segmentRange,
  textOf,
  unavailable,
  type useReprocessSegments,
} from "./useReprocessSegments";

type Segment = ApiSchemas["TranscriptSegment"];
type Stage = ApiSchemas["LiveReprocessRequest"]["stage"];

function Excerpt({ row, term, expanded }: { row: Segment; term: string; expanded: boolean }) {
  const text = textOf(row);
  if (!text)
    return (
      <span className="text-muted">{row.corrected_version_id ? "这段没有文字" : "暂无校对稿"}</span>
    );
  const start = term ? text.toLowerCase().indexOf(term) : -1;
  if (start < 0) return text;
  return (
    <>
      {!expanded && start > 14 && "…"}
      {text.slice(expanded ? 0 : Math.max(0, start - 14), start)}
      <mark className="rounded-sm bg-accent/15 text-accent">
        {text.slice(start, start + term.length)}
      </mark>
      {text.slice(start + term.length)}
    </>
  );
}

export function ReprocessSegments({
  picker,
  stage,
  disabled,
  onSelect,
}: {
  picker: ReturnType<typeof useReprocessSegments>;
  stage: Stage;
  disabled: boolean;
  onSelect: (id: string) => void;
}) {
  const name = useId();
  const current = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const { rows, segment, loading, error, more, isFetching, searching, term } = picker;
  useLayoutEffect(() => {
    // 从费用预览返回时保留原分片及键盘位置。
    if (current.current) {
      current.current.focus({ preventScroll: true });
      current.current.closest("label")?.scrollIntoView({ block: "nearest" });
    } else {
      const body = list.current?.closest('[data-dialog-section="body"]');
      if (body) body.scrollTop = 0;
    }
  }, [term]);
  return (
    <div ref={list} className="space-y-2">
      <div className="flex flex-wrap items-baseline justify-between gap-1 text-xs text-secondary">
        <span>选择分片 · 第 1 部分</span>
        <span role="status">
          {loading || searching
            ? "查找中…"
            : term
              ? "找到 " + String(rows.length) + " 段"
              : "已加载 " + String(rows.length) + " 段"}
        </span>
      </div>
      {loading ? (
        <div role="status" className="flex justify-center gap-2 py-8 text-secondary">
          <Spinner />
          正在定位分片…
        </div>
      ) : (
        <div role="radiogroup" aria-label="选择分片" className="space-y-1.5">
          {rows.map((row) => {
            const active = segment?.id === row.id;
            const blocked = unavailable(row, stage);
            return (
              <label
                key={row.id}
                className={cn(
                  "relative flex cursor-pointer items-center gap-3 rounded-lg border px-3 py-2.5 has-focus-visible:ring-2 has-focus-visible:ring-accent",
                  active
                    ? "border-accent bg-accent-soft"
                    : "border-border hover:border-accent/50 hover:bg-surface-muted/60",
                  (disabled || blocked) && "cursor-default",
                  blocked && "bg-surface-muted/60 text-muted",
                )}
              >
                <input
                  ref={active ? current : undefined}
                  className="sr-only"
                  type="radio"
                  name={name}
                  value={row.id}
                  checked={active}
                  disabled={disabled || blocked}
                  onChange={() => onSelect(row.id)}
                />
                <span className="min-w-0 flex-1">
                  <span
                    className={cn(
                      "flex flex-wrap items-center gap-x-2 text-xs font-medium tabular-nums",
                      active ? "text-accent" : "text-secondary",
                    )}
                  >
                    <Clock3 className="size-3.5" aria-hidden />
                    {segmentRange(row)}
                    <span className="text-muted">#{row.sequence_no}</span>
                  </span>
                  <span
                    className={cn(
                      "mt-1 block text-sm leading-5 wrap-anywhere",
                      !active && "line-clamp-2",
                    )}
                  >
                    {blocked ? (
                      "暂无校对版本，无法重新校对"
                    ) : (
                      <Excerpt row={row} term={term} expanded={active} />
                    )}
                  </span>
                </span>
                <span
                  aria-hidden
                  className={cn(
                    "grid size-4 shrink-0 place-items-center rounded-full border",
                    active ? "border-accent bg-accent text-accent-foreground" : "border-muted/50",
                  )}
                >
                  {active && <Check className="size-3" strokeWidth={3} />}
                </span>
              </label>
            );
          })}
        </div>
      )}
      {error ? (
        <div role="alert" className="py-4 text-center text-secondary">
          <p>分片没有加载完整</p>
          <Button className="mt-2" loading={isFetching} onClick={() => void picker.retry()}>
            重新读取分片
          </Button>
        </div>
      ) : !loading && !searching && !rows.length ? (
        <p role="status" className="py-8 text-center text-secondary">
          {term ? "没找到匹配的分片，请换个关键词或时间。" : "没有可供选择的第一部分分片。"}
        </p>
      ) : (
        more &&
        !searching &&
        !loading && (
          <Button
            className="w-full"
            variant="ghost"
            loading={isFetching}
            disabled={disabled}
            onClick={() => void picker.fetchNextPage()}
          >
            加载更多分片
          </Button>
        )
      )}
    </div>
  );
}
