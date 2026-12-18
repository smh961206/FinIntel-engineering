import { ReadFailure } from "./ReadFailure";
import { MediaVideo } from "./MediaVideo";
import { InlineLoading } from "../../components/ui/skeleton";
import { memo, useState } from "react";
import { gapDescription, gapDuration, gapLabel, offset as clock } from "./playbackTime";
import { ChevronDown, ChevronUp, Film, SkipBack, SkipForward } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";

type Span = ApiSchemas["PlaybackSpan"];

function at(items: Span[], ms: number) {
  return items.findIndex(
    (item) => item.start_ms <= ms && (item.end_ms === null || ms < item.end_ms),
  );
}

const PlaybackSummary = memo(function PlaybackSummary({
  playback,
  end,
}: {
  playback: ApiSchemas["LivePlayback"];
  end: number;
}) {
  const { items, live } = playback;
  let videoMs = live ? live.end_ms - live.start_ms : 0;
  let clips = 0;
  let missingMs = 0;
  let estimated = false;
  let unavailableMs = 0;
  for (const span of items) {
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
  const open = items.at(-1)?.end_ms === null;
  return (
    <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-xs tabular-nums text-secondary sm:text-sm">
      <h2 className="font-semibold text-ink">媒体回放</h2>
      {clips > 0 && <span>{clips} 个片段</span>}
      <span title={live ? "包含当前可回看的直播窗口" : "回放索引中可用的视频片段合计"}>
        有效录像 {clock(videoMs)}
      </span>
      {missingMs > 0 && (
        <span className="text-warning">
          {open ? "已知缺失" : "录像缺失"}
          {estimated ? "约 " : " "}
          {clock(missingMs, missingMs < 1000)}
        </span>
      )}
      {open && <span className="text-warning">末段缺口时长待定</span>}
      {unavailableMs > 0 && <span>录像不可用 {clock(unavailableMs, unavailableMs < 1000)}</span>}
      <span>
        {live || open ? "时间轴至" : "时间轴总长"} {clock(end)}
      </span>
    </div>
  );
});

export function Playback({
  playback,
  start,
  indexFailure,
  onReview,
  onLive,
  recording,
}: {
  playback: ApiSchemas["LivePlayback"];
  start: number | null;
  indexFailure?: React.ReactNode;
  onReview: () => void;
  onLive: () => void;
  recording: boolean;
}) {
  const { live, session_id } = playback;
  const items: Span[] = live
    ? [
        ...playback.items,
        { kind: "VIDEO", segment_id: live.run_id, start_ms: live.start_ms, end_ms: live.end_ms },
      ]
    : playback.items;
  const [mode, setMode] = useState(start === null ? "live" : "review");
  const following = !!live && mode === "live";
  const last = items.at(-1);
  const end = last?.end_ms ?? last?.start_ms ?? 0;
  const [seek, setSeek] = useState({
    ms: start ?? items.find((item) => item.kind === "VIDEO")?.start_ms ?? 0,
    play: false,
    revision: 0,
  });
  const [position, setPosition] = useState(seek.ms);
  const [buffering, setBuffering] = useState(false);
  const [outside, setOutside] = useState(false);
  const [error, setError] = useState("");
  const [hint, setHint] = useState("");
  const [showGaps, setShowGaps] = useState(false);
  const [hover, setHover] = useState<Span | null>(null);
  const [open, setOpen] = useState(true);
  const index = following ? items.length - 1 : at(items, seek.ms);
  const current = items[index];
  const stream = !!live && index === items.length - 1;
  const next = items.find(
    (item) => item.kind === "VIDEO" && item.start_ms > (current?.start_ms ?? seek.ms),
  );
  const previous = [...items]
    .reverse()
    .find((item) => item.kind === "VIDEO" && item.start_ms < (current?.start_ms ?? seek.ms));
  const [preview, setPreview] = useState<number | null>(null);
  const currentEnd = current?.end_ms;
  const right = items[index + 1];
  const left = items[index - 1];
  const gap = current?.kind === "GAP" ? current : null;
  const beforeGap =
    gap && left?.kind === "VIDEO" && left.end_ms === gap.start_ms
      ? Math.max(left.start_ms, gap.start_ms - 3000)
      : null;
  const resume = gap
    ? right?.kind === "VIDEO" && right.start_ms === gap.end_ms
      ? right
      : null
    : next;
  function jump(ms: number, play = false) {
    onReview();
    setMode("review");
    setPosition(ms);
    setBuffering(false);
    setOutside(false);
    setError("");
    setHint("");
    setSeek((old) => ({ ms, play, revision: old.revision + 1 }));
  }
  const notice = indexFailure && (
    <div className="border-b border-border px-4 py-3">{indexFailure}</div>
  );
  if (!last)
    return (
      <div className="surface-panel overflow-hidden">
        {notice}
        <div className="grid min-h-44 place-items-center bg-zinc-950 px-4 text-center text-sm text-zinc-300">
          <div>
            <Film aria-hidden className="mx-auto mb-2 size-7" />
            {recording ? "正在等待首批可播放的直播片段" : "暂无可播放的本地视频"}
          </div>
        </div>
      </div>
    );
  const unavailable = items.filter((item) => item.kind !== "VIDEO");
  const limit = Math.max(0, end - (last.end_ms === null ? 0 : 1));
  const percent = (ms: number) => String((100 * Math.min(ms, end)) / Math.max(end, 1)) + "%";
  const goLive = () => {
    if (!live) return;
    onLive();
  };
  return (
    <div className="@container surface-panel overflow-hidden text-sm">
      <div className="flex flex-wrap items-center gap-2 px-4 py-2">
        <PlaybackSummary playback={playback} end={end} />
        {unavailable.length > 0 && (
          <button
            type="button"
            className="inline-flex items-center gap-1 rounded-md bg-warning/10 px-2 py-1 text-xs font-medium text-warning hover:bg-warning/20"
            aria-expanded={showGaps}
            onClick={() => setShowGaps(!showGaps)}
          >
            {unavailable.length} 处录像缺口{" "}
            {showGaps ? (
              <ChevronUp aria-hidden className="size-3.5" />
            ) : (
              <ChevronDown aria-hidden className="size-3.5" />
            )}
          </button>
        )}
        <button
          type="button"
          aria-label={open ? "收起媒体回放" : "展开媒体回放"}
          className="ml-auto flex items-center rounded-md p-2 hover:bg-surface-muted"
          aria-expanded={open}
          onClick={() => {
            if (open && !outside) {
              // 分片终点为开区间。收起再展开不能把整场末尾误判为未登记位置。
              const ms = currentEnd != null && position >= currentEnd ? currentEnd - 1 : position;
              setSeek((old) => ({ ...old, ms, play: false }));
            }
            setBuffering(false);
            setOpen(!open);
          }}
        >
          <span className="ml-auto inline-flex items-center gap-1 text-xs font-medium text-accent">
            {open ? (
              <>
                收起
                <ChevronUp aria-hidden className="size-4" />
              </>
            ) : (
              <>
                展开
                <ChevronDown aria-hidden className="size-4" />
              </>
            )}
          </span>
        </button>
      </div>
      {showGaps && unavailable.length > 0 && (
        <div className="max-h-48 overflow-y-auto border-t border-border p-2">
          {unavailable.map((span) => (
            <button
              type="button"
              key={span.start_ms}
              className="block w-full rounded-md px-3 py-2 text-left text-xs tabular-nums text-secondary hover:bg-surface-muted hover:text-accent"
              onClick={() => {
                setOpen(true);
                setShowGaps(false);
                jump(span.start_ms);
              }}
            >
              {gapDescription(span)}
            </button>
          ))}
        </div>
      )}
      {notice}
      {open && (
        <div className="grid min-w-0 items-center gap-4 border-t border-border p-3 @[43rem]:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] @[43rem]:gap-6 @[43rem]:p-4">
          <div className="col-span-full flex flex-wrap items-center gap-2">
            <Button
              size="compact"
              variant={following ? "primary" : "secondary"}
              disabled={!live}
              aria-pressed={following}
              onClick={goLive}
            >
              实时直播
            </Button>
            <Button
              size="compact"
              variant={following ? "secondary" : "primary"}
              aria-pressed={!following}
              onClick={() => {
                if (following)
                  jump(Math.max(live.start_ms, Math.min(position || end, end - 1) - 30000), true);
              }}
            >
              时间轴回放
            </Button>
            <span className="text-xs text-secondary">
              {!live
                ? recording
                  ? "等待直播片段，可先回看已录内容"
                  : "暂无实时源，可回看已录内容"
                : following
                  ? "跟随最新封存片段 · 存在延迟"
                  : "拖动进度条回看，点击实时直播返回"}
            </span>
          </div>
          {current?.kind === "VIDEO" && current.segment_id && currentEnd != null && !outside ? (
            <div className="relative">
              {buffering && (
                <InlineLoading
                  label="正在缓冲"
                  className="fi-refresh pointer-events-none absolute top-3 left-3 z-10 rounded-md bg-surface/95 px-2 py-1 text-xs"
                />
              )}
              <MediaVideo
                onWaiting={() => setBuffering(true)}
                onSeeking={() => setBuffering(true)}
                onSeeked={() => setBuffering(false)}
                onPlaying={() => {
                  setBuffering(false);
                  setHint("");
                }}
                onCanPlay={() => setBuffering(false)}
                onPause={() => setBuffering(false)}
                key={`${current.segment_id}:${seek.revision}`}
                stream={stream}
                follow={following}
                report={setError}
                startSeconds={following ? 0 : Math.max(0, (seek.ms - current.start_ms) / 1000)}
                muted={following}
                autoPlay={following}
                aria-label="录像播放器"
                className="aspect-video max-h-[35vh] w-full rounded-md bg-black"
                controls
                playsInline
                preload="metadata"
                url={
                  stream
                    ? `/api/v1/live-sessions/${encodeURIComponent(session_id)}/hls/${encodeURIComponent(current.segment_id)}/index.m3u8`
                    : `/api/v1/live-sessions/${encodeURIComponent(session_id)}/playback/${encodeURIComponent(current.segment_id)}`
                }
                onPlay={following ? undefined : onReview}
                onLoadedMetadata={(event) => {
                  const video = event.currentTarget;
                  if (following) {
                    video.currentTime = Math.max(0, (currentEnd - current.start_ms) / 1000 - 36);
                    return;
                  }
                  const offset = (seek.ms - current.start_ms) / 1000;
                  if (!stream && (!Number.isFinite(video.duration) || offset >= video.duration)) {
                    setOutside(true);
                    return;
                  }
                  video.currentTime = offset;
                  if (seek.play)
                    void video.play().catch(() => {
                      if (video.isConnected) setHint("请点击播放继续。");
                    });
                }}
                onTimeUpdate={(event) =>
                  setPosition(
                    Math.min(
                      currentEnd,
                      current.start_ms + Math.round(event.currentTarget.currentTime * 1000),
                    ),
                  )
                }
                onError={() => {
                  setBuffering(false);
                  setError("录像加载失败，请检查登录状态或文件是否可用。");
                }}
                onEnded={() => {
                  if (!right) {
                    setHint("已到录像末尾。");
                    return;
                  }
                  jump(currentEnd, right.kind === "VIDEO" && right.start_ms === current.end_ms);
                }}
              />
            </div>
          ) : (
            <div className="rounded-md bg-surface-muted p-3" role="status">
              <p className="font-medium">
                {outside
                  ? "此位置超出片内可播放范围"
                  : current?.kind === "GAP"
                    ? `此处${gapLabel(current)}，已停止回放`
                    : current
                      ? "此段录像不可用"
                      : "此处没有已登记录像"}
              </p>
              {outside && current && (
                <Button size="compact" onClick={() => jump(current.start_ms)}>
                  返回本片开头
                </Button>
              )}
              {current && !outside && (
                <p className="mt-1 tabular-nums">
                  {clock(current.start_ms, true)} –{" "}
                  {current.end_ms === null ? "尚未恢复" : clock(current.end_ms, true)}
                </p>
              )}
              {gap && gap.end_ms !== null && (
                <p className="mt-1 text-secondary">
                  {gap.gap_precision === "WALL_CLOCK_ESTIMATE" ? "按本机时钟估算，缺失约" : "缺失"}{" "}
                  {gapDuration(gap)}
                  {!resume && " · 恢复点暂无可播放录像"}
                </p>
              )}
              <div className="mt-2 flex flex-wrap gap-2">
                {beforeGap !== null && (
                  <Button size="compact" onClick={() => jump(beforeGap, true)}>
                    {gap?.gap_cause === "DISCONNECT" ? "回看断流前" : "回看缺口前"}
                  </Button>
                )}
                {resume && (
                  <Button
                    variant="primary"
                    size="compact"
                    onClick={() => jump(resume.start_ms, true)}
                  >
                    {gap ? "跳过缺口" : "下一可播放片段"} · {clock(resume.start_ms, true)}
                  </Button>
                )}
              </div>
            </div>
          )}
          <div className="min-w-0 space-y-2">
            {error ? (
              <ReadFailure
                name={following ? "直播播放" : "录像播放"}
                message={error}
                retry={() => (following ? goLive() : jump(position, true))}
              />
            ) : (
              hint && (
                <p role="status" className="text-secondary">
                  {hint}
                </p>
              )
            )}
            <div className="flex justify-between text-xs tabular-nums text-secondary">
              <span>会话位置 {clock(preview ?? position)}</span>
              <span>{clock(end)}</span>
            </div>
            <div
              className="relative flex h-7 items-center"
              onPointerLeave={() => setHover(null)}
              onPointerMove={(event) => {
                const bounds = event.currentTarget.getBoundingClientRect();
                const ms = Math.max(
                  0,
                  Math.min(
                    limit,
                    ((event.clientX - bounds.left - 8) / Math.max(1, bounds.width - 16)) * limit,
                  ),
                );
                setHover(
                  unavailable.find(
                    (span) => ms >= span.start_ms && (span.end_ms === null || ms < span.end_ms),
                  ) ?? null,
                );
              }}
            >
              {hover && unavailable.includes(hover) && (
                <span
                  role="tooltip"
                  className="pointer-events-none absolute inset-x-0 bottom-full z-10 mx-auto w-fit max-w-full rounded-md bg-ink px-3 py-2 text-xs tabular-nums text-surface shadow-md"
                >
                  {gapDescription(hover)}
                </span>
              )}
              <div
                aria-hidden
                className="pointer-events-none absolute inset-x-2 h-1.5 overflow-hidden rounded-full bg-border"
              >
                <div className="h-full bg-accent" style={{ width: percent(preview ?? position) }} />
                {unavailable.map((span) => (
                  <span
                    key={span.start_ms}
                    className="absolute inset-y-0 min-w-[2px] bg-orange-500"
                    style={{
                      left: span.end_ms === null ? "calc(100% - 2px)" : percent(span.start_ms),
                      width: span.end_ms === null ? "2px" : percent(span.end_ms - span.start_ms),
                    }}
                  />
                ))}
              </div>
              <input
                className="relative h-7 w-full cursor-pointer appearance-none bg-transparent accent-accent [&::-webkit-slider-thumb]:size-4 [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:bg-accent [&::-moz-range-thumb]:bg-accent"
                aria-label="会话回放位置"
                title="左右方向键移动 5 秒，按住 Shift 移动 1 秒"
                type="range"
                min={0}
                max={limit}
                step={1}
                value={Math.min(limit, preview ?? position)}
                aria-valuetext={clock(preview ?? position, true)}
                onKeyDown={(event) => {
                  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
                  event.preventDefault();
                  const delta = event.shiftKey ? 1000 : 5000;
                  jump(
                    Math.max(
                      0,
                      Math.min(limit, position + (event.key === "ArrowLeft" ? -delta : delta)),
                    ),
                  );
                }}
                onPointerDown={(event) => {
                  event.currentTarget.setPointerCapture(event.pointerId);
                  setPreview(position);
                }}
                onPointerCancel={() => setPreview(null)}
                onPointerUp={(event) => {
                  setPreview(null);
                  jump(event.currentTarget.valueAsNumber, true);
                }}
                onChange={(event) =>
                  preview === null
                    ? jump(event.currentTarget.valueAsNumber)
                    : setPreview(event.currentTarget.valueAsNumber)
                }
              />
            </div>
            <div className="grid grid-cols-2 gap-2 @[24rem]:flex @[24rem]:flex-wrap @[24rem]:justify-between">
              <Button size="compact" onClick={() => jump(Math.max(0, position - 10000), true)}>
                后退 10 秒
              </Button>
              <Button size="compact" onClick={() => jump(Math.min(limit, position + 10000), true)}>
                前进 10 秒
              </Button>
              <Button
                size="compact"
                disabled={!previous}
                onClick={() => previous && jump(previous.start_ms)}
              >
                <SkipBack aria-hidden />
                上一片
              </Button>
              <Button size="compact" disabled={!next} onClick={() => next && jump(next.start_ms)}>
                下一片
                <SkipForward aria-hidden />
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
