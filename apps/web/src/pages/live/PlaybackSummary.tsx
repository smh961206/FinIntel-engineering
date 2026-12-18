import { useId, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, ClockAlert, Film } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { cn } from "../../lib/utils";
import { gapDescription, gapDuration, gapLabel, offset } from "./playbackTime";

type PlaybackIndex = ApiSchemas["LivePlayback"];

function summarize({ items, live }: PlaybackIndex) {
  let videoMs = live ? live.end_ms - live.start_ms : 0;
  let clips = 0;
  let missingMs = 0;
  let estimated = false;
  let unavailableMs = 0;
  const gaps: PlaybackIndex["items"] = [];
  for (const span of items) {
    if (span.kind === "GAP") gaps.push(span);
    if (span.end_ms === null) continue;
    const duration = span.end_ms - span.start_ms;
    if (span.kind === "VIDEO") {
      clips++;
      videoMs += duration;
    } else if (span.kind === "GAP") {
      missingMs += duration;
      estimated ||= span.gap_precision !== "PTS";
    } else {
      unavailableMs += duration;
    }
  }
  return { videoMs, clips, missingMs, estimated, unavailableMs, gaps };
}

function Duration({
  label,
  value,
  warning,
  title,
}: {
  label: string;
  value: string;
  warning?: boolean;
  title?: string;
}) {
  return (
    <div
      title={title}
      className={cn(
        "min-w-max flex-1 pl-2 first:pl-0 @[20rem]:pl-3 @sm:pl-5",
        warning && "text-warning",
      )}
    >
      <dt>{label}</dt>
      <dd
        className={cn(
          "mt-1 text-[13px] font-semibold @[20rem]:text-sm @sm:text-base",
          !warning && "text-ink",
        )}
      >
        {value}
      </dd>
    </div>
  );
}

export function PlaybackSummary({
  playback,
  end,
  onGap,
}: {
  playback: PlaybackIndex;
  end: number;
  onGap: (ms: number) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const listId = useId();
  const { videoMs, clips, missingMs, estimated, unavailableMs, gaps } = useMemo(
    () => summarize(playback),
    [playback],
  );
  const open = playback.items.at(-1)?.end_ms === null;
  return (
    <div className="@container text-xs tabular-nums text-secondary">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 pt-2 @sm:px-4">
        <h2 className="flex min-h-8 items-center gap-2 text-sm font-semibold text-ink">
          <Film aria-hidden className="hidden size-4 text-muted @[20rem]:block" />
          媒体回放
        </h2>
        {clips > 0 && <span className="text-muted">{clips} 个片段</span>}
        {gaps.length > 0 && (
          <button
            type="button"
            aria-expanded={expanded}
            aria-controls={listId}
            className="ml-auto inline-flex min-h-8 items-center gap-1 rounded-lg bg-warning/10 px-2 font-medium text-warning hover:bg-warning/15 pointer-coarse:min-h-11"
            onClick={() => setExpanded(!expanded)}
          >
            <ClockAlert aria-hidden className="size-3.5" />
            {gaps.length} 处录像缺口
            <ChevronDown aria-hidden className={cn("size-4", expanded && "rotate-180")} />
          </button>
        )}
      </div>
      <dl className="flex flex-wrap gap-y-3 divide-x divide-border px-3 pt-2 pb-4 @sm:px-4">
        <Duration
          label="有效录像"
          value={offset(videoMs)}
          title={playback.live ? "包含当前可回看的直播窗口" : "回放索引中可用的视频片段合计"}
        />
        {missingMs > 0 && (
          <Duration
            warning
            label={open ? "已知缺失" : "录像缺失"}
            value={(estimated ? "约 " : "") + offset(missingMs, missingMs < 1000)}
          />
        )}
        <Duration label={playback.live || open ? "时间轴至" : "时间轴总长"} value={offset(end)} />
      </dl>
      {(open || unavailableMs > 0) && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 px-3 pb-3 @sm:px-4">
          {open && <span className="text-warning">末段缺口时长待定</span>}
          {unavailableMs > 0 && (
            <span>录像不可用 {offset(unavailableMs, unavailableMs < 1000)}</span>
          )}
        </div>
      )}
      {gaps.length > 0 && (
        <ul
          id={listId}
          hidden={!expanded}
          className="app-scrollbar max-h-44 overflow-y-auto border-t border-border p-1"
        >
          {expanded &&
            gaps.map((gap) => (
              <li key={gap.start_ms}>
                <button
                  type="button"
                  className="grid min-h-11 w-full grid-cols-[1fr_auto_auto] items-center gap-x-2 gap-y-0.5 rounded-lg px-2 py-1 text-left hover:bg-surface-muted focus-visible:-outline-offset-2 @sm:flex @sm:gap-3 @sm:px-3"
                  aria-label={"定位至" + gapDescription(gap)}
                  title={gapDescription(gap)}
                  onClick={() => onGap(gap.start_ms)}
                >
                  <span className="font-medium text-warning">{gapLabel(gap)}</span>
                  <span className="col-span-2 row-start-2 text-ink @sm:mr-auto">
                    {offset(gap.start_ms, true)} –{" "}
                    {gap.end_ms === null ? "尚未恢复" : offset(gap.end_ms, true)}
                  </span>
                  {gap.end_ms !== null && (
                    <span>
                      {gap.gap_precision === "WALL_CLOCK_ESTIMATE" && "约 "}
                      {gapDuration(gap)}
                    </span>
                  )}
                  <ChevronRight
                    aria-hidden
                    className="col-start-3 row-span-2 row-start-1 size-4 shrink-0 text-muted"
                  />
                </button>
              </li>
            ))}
        </ul>
      )}
    </div>
  );
}
