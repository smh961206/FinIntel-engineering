import { Bookmark, List, X } from "lucide-react";
import { useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "../../components/ui/popover";
import { cn } from "../../lib/utils";
import type { useBookmarks } from "./useBookmarks";

export function BookmarkActions({
  bookmarks,
  position,
  current,
  format,
  available,
  label,
  jump,
  fullscreen,
}: {
  bookmarks: ReturnType<typeof useBookmarks>;
  position: number | null;
  current: () => number | null;
  format: (ms: number) => string;
  available: (ms: number) => boolean;
  label: (ms: number) => string | undefined;
  jump: (ms: number) => void;
  fullscreen: boolean;
}) {
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const { marks, error, update } = bookmarks;
  const selected =
    position !== null && marks.some((ms) => Math.floor(ms / 1000) === Math.floor(position / 1000));
  const action = selected ? "取消当前重点" : "收藏当前重点";
  return (
    <div ref={setContainer} className="flex items-center rounded-control bg-black/70 text-white">
      <button
        type="button"
        aria-label={action}
        aria-pressed={selected}
        title={action}
        className="grid size-8 place-items-center rounded-control hover:bg-white/15 disabled:opacity-40 pointer-coarse:h-11"
        disabled={position === null}
        onClick={() => {
          const ms = current();
          if (ms !== null)
            update(
              ms,
              marks.some((item) => Math.floor(item / 1000) === Math.floor(ms / 1000)),
            );
        }}
      >
        <Bookmark
          aria-hidden
          className={cn("size-4", selected && "fill-amber-300 text-amber-300")}
        />
      </button>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          aria-label="重点收藏"
          title="查看本场重点收藏"
          className="flex h-8 min-w-8 items-center justify-center gap-1 rounded-control px-1 hover:bg-white/15 data-[state=open]:bg-white/20 pointer-coarse:h-11"
        >
          <List aria-hidden className="size-4" />
          {marks.length > 0 && (
            <span aria-live="polite" className="text-amber-300 tabular-nums @max-[20rem]:sr-only">
              {marks.length}
            </span>
          )}
        </PopoverTrigger>
        <PopoverContent
          container={fullscreen ? container : null}
          align="end"
          aria-label="本场重点收藏"
          className="w-80 p-3 text-sm"
        >
          <h3 className="font-medium">重点收藏 · {marks.length}</h3>
          <p className="mt-1 text-xs text-muted">仅保存在此浏览器，收藏不会延长录像保留期。</p>
          {error && (
            <p role="alert" className="pt-2 text-xs text-danger">
              {error}
            </p>
          )}
          {!marks.length && !error && (
            <p className="py-5 text-center text-muted">点击书签图标，收藏当前播放位置</p>
          )}
          {open && (
            <ul className="app-scrollbar mt-2 max-h-[40dvh] divide-y divide-border overflow-y-auto">
              {marks.map((ms) => {
                const canPlay = available(ms);
                const time = format(ms);
                return (
                  <li className="flex items-center gap-1" key={ms}>
                    <button
                      type="button"
                      className="flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-control px-1 text-left hover:bg-surface-muted disabled:text-muted"
                      disabled={!canPlay}
                      onClick={() => {
                        setOpen(false);
                        jump(ms);
                      }}
                    >
                      <span className="shrink-0 font-medium tabular-nums">{time}</span>
                      <span className="truncate text-xs">
                        {canPlay ? label(ms) || "从这里播放" : "录像暂不可用"}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="grid size-9 shrink-0 place-items-center rounded-control text-muted hover:bg-surface-muted pointer-coarse:size-11"
                      aria-label={"移除重点 " + time}
                      onClick={() => update(ms, true)}
                    >
                      <X aria-hidden className="size-4" />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </PopoverContent>
      </Popover>
      {error && !open && (
        <span role="alert" className="absolute top-full right-0 rounded bg-black/90 px-2 py-1">
          {error}
        </span>
      )}
    </div>
  );
}
