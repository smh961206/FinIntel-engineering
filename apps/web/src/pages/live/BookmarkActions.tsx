import { Bookmark, ChevronDown, X, Pencil, Repeat2, RefreshCw } from "lucide-react";
import { useId, useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "../../components/ui/popover";
import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";
import type { SyncedBookmarks } from "./useSyncedBookmarks";
import type { PlaybackLoop } from "./playbackLoop";
import { cn } from "../../lib/utils";
import type { useBookmarks } from "./useBookmarks";

export function BookmarkActions({
  bookmarks,
  sync,
  loop,
  loopMessage,
  selectLoop,
  position,
  current,
  format,
  available,
  label,
  jump,
  fullscreen,
}: {
  bookmarks: ReturnType<typeof useBookmarks>;
  sync: SyncedBookmarks | undefined;
  loop: PlaybackLoop | null;
  loopMessage: string;
  selectLoop: (ms: number | null) => void;
  position: number | null;
  current: () => number | null;
  format: (ms: number, precise?: boolean) => string;
  available: (ms: number) => boolean;
  label: (ms: number) => string | undefined;
  jump: (ms: number) => void;
  fullscreen: boolean;
}) {
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const editorId = useId();
  const [open, setOpen] = useState(false);
  const [expandLoop, setExpandLoop] = useState(false);
  const showLoop = expandLoop || !!loop;
  const { marks, error, update } = bookmarks;
  const [draft, setDraft] = useState<{
    ms: number;
    original: string;
    text: string;
    revision: number;
  } | null>(null);
  const selectingEnd = loop?.end === null;
  const point = selectingEnd ? "B" : "A";
  const latest = sync?.items.find((item) => item.ms === draft?.ms);
  const stale = !!draft && latest?.note !== draft.original;
  const busy = sync?.busy ?? false;
  function choose(ms: number | null) {
    if (ms === null) return;
    selectLoop(ms);
    if (!selectingEnd) setOpen(false);
  }
  const selected =
    position !== null && marks.some((ms) => Math.floor(ms / 1000) === Math.floor(position / 1000));
  const action = selected ? "取消当前重点" : "收藏当前重点";
  return (
    <div ref={setContainer} className="flex items-center rounded-full bg-white/10">
      <button
        type="button"
        aria-label={action}
        aria-pressed={selected}
        title={action}
        className="grid size-9 place-items-center rounded-full hover:bg-white/15 disabled:opacity-40 pointer-coarse:size-11"
        disabled={position === null || busy}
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
          className={cn("size-[18px]", selected && "fill-amber-300 text-amber-300")}
        />
      </button>
      <Popover
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) setExpandLoop(false);
          if (next && !busy) sync?.refresh();
        }}
      >
        <PopoverTrigger
          aria-label="重点收藏"
          title="重点收藏与 A-B 循环"
          className="relative flex h-9 min-w-9 shrink-0 items-center justify-center rounded-full px-1 text-white/85 hover:bg-white/15 data-[state=open]:bg-white/20 pointer-coarse:h-11 pointer-coarse:min-w-11"
        >
          {loop ? (
            <span className="font-medium text-amber-300">{selectingEnd ? "A" : "A-B"}</span>
          ) : marks.length > 0 ? (
            <span aria-live="polite" className="tabular-nums">
              {marks.length}
            </span>
          ) : null}
          <ChevronDown aria-hidden className="size-3.5" />
          {error && <span className="absolute right-1 top-1 size-1.5 rounded-full bg-amber-400" />}
        </PopoverTrigger>
        <PopoverContent
          container={fullscreen ? container : null}
          align="end"
          aria-label="本场重点收藏"
          className="w-[23rem] p-3 text-sm"
        >
          <div className="flex items-center justify-between gap-2">
            <h3 className="mr-auto font-medium">重点收藏 · {marks.length}</h3>
            {!draft && !loop && (
              <Button
                type="button"
                size="compact"
                variant="ghost"
                aria-expanded={expandLoop}
                onClick={() => setExpandLoop(!expandLoop)}
              >
                <Repeat2 aria-hidden />
                A-B 循环
                <ChevronDown aria-hidden className={cn(expandLoop && "rotate-180")} />
              </Button>
            )}
            {sync && (
              <Button
                type="button"
                size="iconCompact"
                variant="ghost"
                disabled={busy && !error}
                onClick={sync.refresh}
                title="刷新收藏"
                aria-label="刷新收藏"
              >
                <RefreshCw aria-hidden />
              </Button>
            )}
          </div>
          {error && (
            <p role="alert" className="pt-2 text-xs text-danger">
              {error}
            </p>
          )}
          {draft && sync ? (
            <div className="mt-3 space-y-2">
              <label className="text-xs font-medium" htmlFor={editorId}>
                重点备注 · {format(draft.ms, true)}
              </label>
              <Textarea
                id={editorId}
                rows={4}
                autoFocus
                maxLength={500}
                value={draft.text}
                placeholder="记录这段内容的要点…"
                onChange={(event) => setDraft({ ...draft, text: event.target.value })}
              />
              {stale && (
                <div role="alert" className="text-xs break-words text-danger">
                  {latest ? (
                    <>
                      <p>其他设备已修改，最新备注为「{latest.note || "空"}」</p>
                      <Button
                        type="button"
                        size="compact"
                        onClick={() =>
                          setDraft({
                            ...draft,
                            original: latest.note,
                            revision: sync.revision ?? draft.revision,
                          })
                        }
                      >
                        保留我的草稿继续编辑
                      </Button>
                    </>
                  ) : (
                    "该重点已被移除，草稿仅供复制。"
                  )}
                </div>
              )}
              <div className="flex items-center justify-end gap-2">
                <span className="mr-auto text-xs text-muted">{draft.text.length} / 500</span>
                <Button
                  type="button"
                  size="compact"
                  disabled={busy && !error}
                  onClick={() => setDraft(null)}
                >
                  取消
                </Button>
                <Button
                  type="button"
                  variant="primary"
                  size="compact"
                  disabled={busy || stale}
                  onClick={() => {
                    void sync
                      .note(draft.ms, draft.text, sync.revision ?? draft.revision)
                      .then((saved) => {
                        if (saved) setDraft(null);
                      });
                  }}
                >
                  保存备注
                </Button>
              </div>
            </div>
          ) : (
            <>
              {showLoop && (
                <div className="my-2 rounded-lg bg-surface-muted p-2">
                  <div className="flex flex-wrap items-center gap-1">
                    <span className="mr-auto text-xs text-muted">
                      {loop ? "A-B 循环" : "从播放位置或收藏中选点"}
                    </span>
                    {!loop?.end && (
                      <Button
                        type="button"
                        size="compact"
                        disabled={position === null}
                        onClick={() => choose(current())}
                      >
                        设当前为 {point} 点
                      </Button>
                    )}
                    {loop && (
                      <Button
                        type="button"
                        size="compact"
                        onClick={() => {
                          selectLoop(null);
                          setExpandLoop(false);
                        }}
                      >
                        {selectingEnd ? "取消选点" : "退出循环"}
                      </Button>
                    )}
                  </div>
                  {loop && (
                    <p role="status" className="mt-1 text-xs tabular-nums text-accent">
                      A {format(loop.start, true)} ·{" "}
                      {loop.end === null ? "请选择稍后的 B 点" : "B " + format(loop.end, true)}
                    </p>
                  )}
                  {loopMessage && (
                    <p role="alert" className="mt-1 text-xs text-danger">
                      {loopMessage}
                    </p>
                  )}
                </div>
              )}
              {!marks.length && !error && !busy && (
                <p className="py-4 text-center text-muted">点击书签图标，收藏当前播放位置</p>
              )}
              {open && (
                <ul className="app-scrollbar max-h-[40dvh] divide-y divide-border overflow-y-auto">
                  {marks.map((ms, index) => {
                    const canPlay = available(ms);
                    const time = format(ms);
                    const note = sync?.items[index]?.note ?? "";
                    return (
                      <li key={ms} className="flex items-center gap-0.5 py-1">
                        <button
                          type="button"
                          className="flex min-h-11 min-w-0 flex-1 flex-col items-start justify-center rounded-control px-1 text-left hover:bg-surface-muted disabled:text-muted"
                          disabled={!canPlay}
                          onClick={() => {
                            setOpen(false);
                            jump(ms);
                          }}
                        >
                          <span className="font-medium tabular-nums text-accent">{time}</span>
                          {note && (
                            <span className="line-clamp-2 w-full text-xs break-words">{note}</span>
                          )}
                          {(!note || !canPlay) && (
                            <span className="w-full truncate text-xs text-muted">
                              {canPlay ? label(ms) || "从这里播放" : "录像暂不可用"}
                            </span>
                          )}
                        </button>
                        {showLoop && !loop?.end && (
                          <Button
                            type="button"
                            size="iconCompact"
                            variant="ghost"
                            disabled={!canPlay}
                            aria-label={"设为 " + point + " 点 " + time}
                            title={"设为 " + point + " 点"}
                            onClick={() => choose(ms)}
                          >
                            {point}
                          </Button>
                        )}
                        {sync && (
                          <Button
                            type="button"
                            size="iconCompact"
                            variant="ghost"
                            disabled={busy}
                            title="编辑备注"
                            aria-label={"编辑备注 " + time}
                            onClick={() =>
                              setDraft({
                                ms,
                                original: note,
                                text: note,
                                revision: sync.revision ?? 0,
                              })
                            }
                          >
                            <Pencil aria-hidden />
                          </Button>
                        )}
                        <Button
                          type="button"
                          size="iconCompact"
                          variant="ghost"
                          disabled={busy}
                          title="移除重点"
                          aria-label={"移除重点 " + time}
                          onClick={() => update(ms, true)}
                        >
                          <X aria-hidden />
                        </Button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </>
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
