import { useRef, useState, type Ref } from "react";
import type { ApiSchemas } from "../../api/client";
import { gapDescription, offset } from "./playbackTime";

type Span = ApiSchemas["PlaybackSpan"];

export function PlaybackRail({
  ref,
  topics,
  items,
  end,
  origin = 0,
  position,
  live,
  seek,
}: {
  topics: ApiSchemas["TimelineEntry"][];
  ref: Ref<HTMLInputElement>;
  items: Span[];
  end: number;
  origin?: number;
  position: number;
  live: boolean;
  seek: (ms: number, play?: boolean) => void;
}) {
  const [drag, setDrag] = useState<number | null>(null);
  const [width, setWidth] = useState(0);
  const [hover, setHover] = useState<number | null>(null);
  const draggedToEnd = useRef(false);
  const edgeFollowRequested = useRef(false);
  const value = Math.max(origin, Math.min(end, drag ?? position));
  const point = drag ?? hover;
  const topic =
    point === null
      ? undefined
      : topics.find(
          (t) =>
            t.start_ms !== null && t.end_ms !== null && point >= t.start_ms && point < t.end_ms,
        );
  const gaps = items.filter((item) => item.kind !== "VIDEO");
  const span = Math.max(end - origin, 1);
  const pct = (ms: number) => String((100 * (ms - origin)) / span) + "%";
  const tolerance = width > 0 ? (span * 3) / width : 0;
  const hit =
    point === null
      ? null
      : gaps.find(
          (g) =>
            point >= g.start_ms &&
            (g.end_ms === null || point < Math.max(g.start_ms + tolerance, g.end_ms)),
        );
  return (
    <div
      className="group/rail relative flex h-7 items-center"
      onPointerLeave={() => setHover(null)}
      onPointerMove={(e) => {
        const box = e.currentTarget.getBoundingClientRect();
        setWidth(Math.max(1, box.width - 14));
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
          className="pointer-events-none absolute bottom-full z-20 w-max max-w-full rounded-md bg-zinc-950/95 px-3 py-2 text-center text-xs leading-5 tabular-nums text-white shadow-lg"
          style={{ left: pct(point), transform: "translateX(-" + pct(point) + ")" }}
        >
          {hit
            ? gapDescription(hit, origin)
            : live && point === end
              ? "直播"
              : offset(Math.max(0, point - origin))}
          {!hit && topic && <span className="block max-w-56 truncate">{topic.heading}</span>}
        </div>
      )}
      <div className="pointer-events-none absolute inset-x-[7px] h-1 rounded-full bg-white/35 transition-[height] group-hover/rail:h-1.5">
        <div className="h-full rounded-full bg-sky-400" style={{ width: pct(value) }} />
        {gaps.map((g) => (
          <button
            type="button"
            key={g.start_ms}
            aria-label={gapDescription(g, origin)}
            className="absolute inset-y-0 min-w-[3px] bg-orange-400 focus-visible:outline-2 focus-visible:outline-white"
            style={{
              left: g.end_ms === null ? "calc(100% - 3px)" : pct(g.start_ms),
              width: g.end_ms === null ? "3px" : pct(g.end_ms - g.start_ms),
            }}
            onFocus={() => setHover(g.start_ms)}
            onBlur={() => setHover(null)}
            onClick={() => seek(g.start_ms)}
          />
        ))}
      </div>
      <input
        ref={ref}
        type="range"
        aria-label="会话回放位置"
        aria-valuetext={live && value === end ? "直播" : offset(value - origin, true)}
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
          if (e.key === "Home" || e.key === "End") {
            e.preventDefault();
            seek(e.key === "End" ? end : origin);
            return;
          }
          if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
          e.preventDefault();
          const delta = e.shiftKey ? 1000 : 5000;
          seek(Math.min(end, Math.max(origin, value + (e.key === "ArrowLeft" ? -delta : delta))));
        }}
      />
    </div>
  );
}
