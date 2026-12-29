import { useRef, useState, type Ref } from "react";
import type { ApiSchemas } from "../../api/client";
import { cn } from "../../lib/utils";
import type { PlaybackLoop } from "./playbackLoop";
import { DragPreview } from "./DragPreview";
import { covers, gapDescription, offset } from "./playbackTime";
import { playbackArrowTarget, playbackKeyBlocked } from "./playbackKeys";
import { railTopicLabel } from "./playbackTopicLabel";

type Span = ApiSchemas["PlaybackSpan"];
type KnownTopic = ApiSchemas["TimelineEntry"] & { start_ms: number; end_ms: number };

function knownTopic(topic: ApiSchemas["TimelineEntry"]): topic is KnownTopic {
  return topic.start_ms !== null && topic.end_ms !== null && topic.end_ms > topic.start_ms;
}

export function PlaybackRail({
  ref,
  topics,
  bookmarks = [],
  loop,
  items,
  end,
  origin = 0,
  windowStart = origin,
  position,
  stepPosition,
  live,
  seek,
  previewBase,
  captionVisible,
  idle = false,
}: {
  bookmarks?: number[];
  loop?: PlaybackLoop | null;
  topics: ApiSchemas["TimelineEntry"][];
  ref: Ref<HTMLInputElement>;
  items: Span[];
  end: number;
  origin?: number;
  windowStart?: number;
  position: number;
  stepPosition?: () => number;
  live: boolean;
  previewBase?: string | undefined;
  captionVisible?: boolean;
  idle?: boolean;
  seek: (ms: number, play?: boolean) => void;
}) {
  const [drag, setDrag] = useState<number | null>(null);
  const [hover, setHover] = useState<number | null>(null);
  const nextRequest = useRef(0);
  const draggedToEnd = useRef(false);
  const edgeFollowRequested = useRef(false);
  const value = Math.max(origin, Math.min(end, drag ?? position));
  const [focusedGap, setFocusedGap] = useState<number | null>(null);
  const point = drag ?? (idle ? null : hover) ?? focusedGap;
  const gaps = items.filter((item) => item.kind !== "VIDEO");
  const knownTopics = topics.filter(knownTopic).sort((a, b) => a.start_ms - b.start_ms);
  const topicNodes = knownTopics.filter(
    (item) =>
      item.start_ms >= windowStart &&
      item.start_ms < end &&
      !gaps.some(
        (gap) =>
          item.start_ms >= gap.start_ms && (gap.end_ms === null || item.start_ms < gap.end_ms),
      ),
  );
  // 常显刻度最多 12 个。悬停和拖动仍按全部主题定位，断流单独绘制。
  const railNodeGap = (end - origin) / 12;
  const railNodes: KnownTopic[] = [];
  let lastNode = Number.NEGATIVE_INFINITY;
  for (const item of topicNodes) {
    if (!railNodes.length || item.start_ms - lastNode >= railNodeGap) {
      railNodes.push(item);
      lastNode = item.start_ms;
    }
  }
  let topic: KnownTopic | undefined;
  let topicUntil: number | undefined;
  if (point !== null) {
    let index = -1;
    for (let i = 0; i < topicNodes.length; i += 1) {
      const item = topicNodes[i];
      if (item && item.start_ms <= point) index = i;
    }
    const candidate = topicNodes[index];
    const next = topicNodes[index + 1];
    const until = next?.start_ms ?? end;
    // 主题节点占据到下一个节点为止的区间，末节点延续到回放末端。
    if (candidate && point < until) {
      topic = candidate;
      topicUntil = until;
    }
  }
  const span = Math.max(end - origin, 1);
  // 坐标要扣除回放原点，区间长度不能再次扣除。可见最小刻度不扩大实际缺口。
  const lengthPct = (duration: number) => String((100 * duration) / span) + "%";
  const pct = (ms: number) => lengthPct(ms - origin);
  const hit =
    point === null
      ? null
      : gaps.find((g) => point >= g.start_ms && (g.end_ms === null || point < g.end_ms));
  const target =
    drag !== null && previewBase && !hit && drag >= windowStart
      ? items.find((item) => item.kind === "VIDEO" && item.segment_id && covers(item, drag))
      : undefined;
  const stream = live && target === items.at(-1);
  const id = target?.segment_id && encodeURIComponent(target.segment_id);
  const url =
    previewBase && id && previewBase + (stream ? "/hls/" + id + "/index.m3u8" : "/playback/" + id);
  return (
    <div
      data-dragging={drag !== null || undefined}
      className="group/rail relative flex h-7 items-center"
      onPointerLeave={() => setHover(null)}
      onPointerMove={(e) => {
        const box = e.currentTarget.getBoundingClientRect();
        setHover(
          Math.round(
            origin +
              span *
                Math.min(1, Math.max(0, (e.clientX - box.left - 7) / Math.max(1, box.width - 14))),
          ),
        );
      }}
    >
      {point !== null && (
        <div
          role="tooltip"
          className={cn(
            "pointer-events-none absolute bottom-full z-20 max-w-full rounded-lg border border-white/10 bg-zinc-950/95 px-2.5 py-1.5 text-xs leading-4 tabular-nums text-white shadow-[0_8px_24px_rgba(0,0,0,0.42)] backdrop-blur-md",
            captionVisible && "mb-16",
            drag !== null && !hit
              ? "flex w-max items-center gap-2 px-1.5 py-1 text-left"
              : topic && !hit
                ? "flex w-max max-w-[min(22rem,100%)] flex-col items-center gap-0.5 whitespace-nowrap @min-[22rem]:flex-row @min-[22rem]:gap-2"
                : "w-max whitespace-normal text-center",
          )}
          style={{
            left: pct(point),
            transform: "translateX(-" + pct(point) + ")",
          }}
        >
          {hit ? (
            gapDescription(hit, origin)
          ) : point < windowStart ? (
            "此前片段暂不可回看"
          ) : drag !== null && point < end ? (
            <>
              {url && (
                <DragPreview
                  key={url + ":" + String(drag) + ":" + String(target.start_ms)}
                  url={url}
                  seconds={(drag - target.start_ms) / 1000}
                  stream={stream}
                  nextRequest={nextRequest}
                />
              )}
              <span className="flex min-w-0 flex-col px-1">
                <span>预览 {offset(point - origin)}</span>
                {topic && (
                  <span className="truncate font-medium text-white/85">
                    {railTopicLabel(topic.heading)}
                  </span>
                )}
              </span>
            </>
          ) : topic ? (
            <>
              <span className="shrink-0 text-[11px] font-medium text-white/80">
                <span className="text-sky-300">预览</span> {offset(Math.max(0, point - origin))}
              </span>{" "}
              <span
                aria-hidden
                className="hidden h-3 w-px shrink-0 bg-white/15 @min-[22rem]:block"
              />{" "}
              <span className="min-w-0 font-medium whitespace-nowrap">
                {railTopicLabel(topic.heading)}
              </span>
            </>
          ) : live && point === end ? (
            "直播"
          ) : (
            <>预览 {offset(Math.max(0, point - origin))}</>
          )}
        </div>
      )}
      <div className="pointer-events-none absolute inset-x-[7px] h-1.5 rounded-full bg-white/20">
        <div className="h-full rounded-full bg-sky-400" style={{ width: pct(value) }} />
        {windowStart > origin && (
          <span
            aria-hidden="true"
            className="absolute inset-y-0 left-0 rounded-l-full bg-zinc-600"
            style={{ width: pct(windowStart) }}
          />
        )}
        {topic && topicUntil !== undefined && !hit && (
          <span
            aria-hidden="true"
            data-topic-range={topic.entry_key}
            className="absolute inset-y-0 rounded-full bg-white/25 transition-[opacity] duration-150"
            style={{
              left: pct(topic.start_ms),
              width: lengthPct(topicUntil - topic.start_ms),
            }}
          />
        )}
        {loop && (
          <span
            aria-hidden
            data-loop-range
            className="absolute inset-y-0 rounded-sm border-x-2 border-amber-300 bg-amber-300/40"
            style={{
              left: pct(loop.start),
              width: lengthPct((loop.end ?? loop.start) - loop.start),
            }}
          />
        )}
        {bookmarks.map((ms) => (
          <span
            aria-hidden
            key={ms}
            data-bookmark={ms}
            className="absolute -top-2 size-1.5 -translate-x-1/2 rotate-45 rounded-[1px] bg-amber-300 ring-1 ring-black/50"
            style={{ left: pct(ms) }}
          />
        ))}
        {gaps.map((g) => (
          <button
            type="button"
            key={g.start_ms}
            aria-label={gapDescription(g, origin)}
            className="absolute inset-y-0 min-w-[3px] bg-orange-400 focus-visible:outline-2 focus-visible:outline-white"
            style={{
              left: g.end_ms === null ? "calc(100% - 3px)" : pct(g.start_ms),
              width: g.end_ms === null ? "3px" : lengthPct(g.end_ms - g.start_ms),
            }}
            onFocus={() => setFocusedGap(g.start_ms)}
            onBlur={() => setFocusedGap(null)}
            onClick={() => {
              setHover(null);
              setFocusedGap(null);
              seek(g.start_ms);
            }}
          />
        ))}
        {railNodes.map((item) => (
          <span
            key={item.entry_key}
            aria-hidden="true"
            data-topic-node={item.entry_key}
            className={cn(
              "pointer-events-none absolute top-1/2 h-1.5 w-0.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white/50 transition-[height,width,background-color,box-shadow] duration-150",
              !hit &&
                topic?.entry_key === item.entry_key &&
                "h-3 w-1 bg-sky-200 shadow-[0_0_0_2px_rgba(56,189,248,0.24),0_2px_5px_rgba(0,0,0,0.55)]",
            )}
            style={{ left: pct(item.start_ms) }}
          />
        ))}
      </div>
      <input
        ref={ref}
        type="range"
        aria-label="会话回放位置"
        aria-keyshortcuts="ArrowLeft ArrowRight Shift+ArrowLeft Shift+ArrowRight Home End"
        title="左右键调整 5 秒，按住 Shift 调整 30 秒"
        aria-valuetext={
          value < windowStart
            ? "此前片段暂不可回看"
            : live && value === end
              ? "直播"
              : offset(value - origin, true)
        }
        min={origin}
        max={end}
        step={1}
        value={value}
        className="relative h-7 w-full cursor-pointer touch-none appearance-none bg-transparent accent-sky-400 [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:border-sky-400 [&::-moz-range-thumb]:bg-white [&::-webkit-slider-thumb]:size-3.5 [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:border-[3px] [&::-webkit-slider-thumb]:border-sky-400 [&::-webkit-slider-thumb]:bg-white"
        onPointerDown={(e) => {
          e.currentTarget.setPointerCapture(e.pointerId);
          setDrag(value);
          draggedToEnd.current = value >= end;
          edgeFollowRequested.current = false;
        }}
        onLostPointerCapture={() => {
          setDrag(null);
          setHover(null);
        }}
        onPointerCancel={() => {
          setDrag(null);
          setHover(null);
          draggedToEnd.current = false;
          edgeFollowRequested.current = false;
        }}
        onPointerUp={(e) => {
          setDrag(null);
          setHover(null);
          // 拖动期间直播窗口仍会增长；曾到达最右端时按最新边缘进入直播。
          const edge = draggedToEnd.current || e.currentTarget.valueAsNumber >= end;
          const alreadyRequested = edgeFollowRequested.current;
          draggedToEnd.current = false;
          edgeFollowRequested.current = false;
          if (!(edge && alreadyRequested)) {
            seek(edge ? end : e.currentTarget.valueAsNumber, true);
          }
        }}
        onChange={(e) => {
          const next = e.currentTarget.valueAsNumber;
          if (drag === null) {
            seek(next);
            return;
          }
          const edge = next >= Number(e.currentTarget.max);
          draggedToEnd.current = edge;
          if (!edge) edgeFollowRequested.current = false;
          setDrag(next);
          if (edge && live && !edgeFollowRequested.current) {
            edgeFollowRequested.current = true;
            seek(end, true);
          }
        }}
        onKeyDown={(e) => {
          if (
            playbackKeyBlocked(e.nativeEvent) ||
            e.currentTarget.closest('[data-pip-outlet="background"]')
          )
            return;
          if (e.key === "Home" || e.key === "End") {
            e.preventDefault();
            seek(e.key === "End" ? end : origin);
            return;
          }
          const target = playbackArrowTarget(
            e.nativeEvent,
            drag ?? stepPosition?.() ?? value,
            origin,
            end,
          );
          if (target === null) return;
          e.preventDefault();
          seek(target);
        }}
      />
    </div>
  );
}
