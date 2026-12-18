import { memo, useCallback, useEffect, useRef, useState } from "react";
import {
  Film,
  Maximize,
  Minimize,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Volume2,
  VolumeX,
  Radio,
} from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { InlineLoading } from "../../components/ui/skeleton";
import { MediaVideo } from "./MediaVideo";
import { PlaybackRail } from "./PlaybackRail";
import { gapDuration, gapLabel, offset as clock } from "./playbackTime";
import { cn } from "../../lib/utils";
import { ReadFailure } from "./ReadFailure";

type Span = ApiSchemas["PlaybackSpan"];

const iconButton =
  "inline-flex size-8 shrink-0 items-center justify-center rounded-md text-white hover:bg-white/20 disabled:opacity-40 [&_svg]:size-[19px]";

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
  const last = items.at(-1);
  const end = last?.end_ms ?? last?.start_ms ?? 0;
  const [seek, setSeek] = useState({
    ms: start ?? items.find((s) => s.kind === "VIDEO")?.start_ms ?? 0,
    play: false,
    revision: 0,
    follow: start === null,
  });
  const [position, setPosition] = useState(seek.ms);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(!!live && start === null);
  const [volume, setVolume] = useState(1);
  const [rate, setRate] = useState(1);
  const [buffering, setBuffering] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [outside, setOutside] = useState(false);
  const [error, setError] = useState("");
  const reportError = useCallback((message: string) => {
    setPlaying(false);
    setBuffering(false);
    setReloading(false);
    setError(message);
  }, []);
  const [hint, setHint] = useState("");
  const [finished, setFinished] = useState(false);
  const [overControls, setOverControls] = useState(false);
  const [idle, setIdle] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [delayed, setDelayed] = useState(false);
  const frame = useRef<HTMLDivElement>(null);
  const timer = useRef<number | undefined>(undefined);
  // HLS 退场后用最后播放的会话时间落到归档，避免退回首片或之前的拖动起点。
  const [run, setRun] = useState(live?.run_id);
  if (run !== live?.run_id) {
    setRun(live?.run_id);
    setReloading(false);
    if (run && (!live || !seek.follow || delayed)) {
      setSeek({ ...seek, ms: position, follow: false, play: playing, revision: seek.revision + 1 });
      setError("");
      setBuffering(false);
      setPlaying(false);
    } else if (live && seek.follow) {
      setMuted(true);
      setFinished(false);
      setError("");
    }
  }
  const followSource = !!live && seek.follow;
  const following = followSource && !delayed;
  const index = followSource
    ? items.length - 1
    : items.findIndex((s) => s.start_ms <= seek.ms && (s.end_ms === null || seek.ms < s.end_ms));
  const current = items[index];
  const stream = !!live && index === items.length - 1;
  const left = items[index - 1];
  const right = items[index + 1];
  const gap = current?.kind === "GAP" ? current : null;
  const beforeGap =
    gap && left?.kind === "VIDEO" && left.end_ms === gap.start_ms
      ? Math.max(left.start_ms, gap.start_ms - 3000)
      : null;
  const resume = gap
    ? right?.kind === "VIDEO" && right.start_ms === gap.end_ms
      ? right
      : null
    : items.find((s) => s.kind === "VIDEO" && s.start_ms > (current?.start_ms ?? seek.ms));
  const playable =
    current?.kind === "VIDEO" && current.segment_id && current.end_ms !== null && !outside;
  const base = "/api/v1/live-sessions/" + encodeURIComponent(session_id);
  const cursor = following ? end : position;
  function wake() {
    setIdle(false);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setIdle(true), 2600);
  }
  useEffect(() => {
    const sync = () => setFullscreen(document.fullscreenElement === frame.current);
    document.addEventListener("fullscreenchange", sync);
    return () => {
      window.clearTimeout(timer.current);
      document.removeEventListener("fullscreenchange", sync);
    };
  }, []);
  // 回放时刷新等同于返回直播，已跟随时仅重建播放器，保留文字阅读状态。
  function reloadLive() {
    if (following) {
      setError("");
      setHint("");
      setPlaying(false);
      setBuffering(false);
      setSeek((old) => ({ ...old, revision: old.revision + 1 }));
    } else {
      jump(end, true);
    }
    setReloading(true);
    wake();
  }
  useEffect(() => {
    if (!reloading) return;
    // 网络挂起时也允许用户再次刷新。
    const timeout = window.setTimeout(() => setReloading(false), 10000);
    return () => window.clearTimeout(timeout);
  }, [reloading]);
  function jump(ms: number, play = playing, advance = false) {
    const edge = !!live && ms >= end;
    const target = Math.max(0, Math.min(ms, last?.end_ms === null ? end : end - 1));
    if (edge) onLive();
    else onReview();
    setDelayed(false);
    setReloading(false);
    setPosition(target);
    setBuffering(false);
    setPlaying(false);
    setOutside(false);
    setFinished(false);
    setError("");
    setHint("");
    setSeek((old) => ({
      ms: target,
      play: edge || play,
      follow: edge,
      revision: old.revision + (advance ? 0 : 1),
    }));
  }
  function playVideo(video: HTMLVideoElement) {
    void Promise.resolve(video.play()).catch(() => {
      if (video.isConnected) setHint("请点击播放继续。");
    });
  }
  function toggle() {
    const video = frame.current?.querySelector("video:not([hidden])");
    if (!(video instanceof HTMLVideoElement)) return;
    if (finished) jump(items.find((item) => item.kind === "VIDEO")?.start_ms ?? 0, true);
    else if (video.paused) playVideo(video);
    else video.pause();
  }
  function expand() {
    const box = frame.current;
    if (!box) return;
    if (document.fullscreenElement) void document.exitFullscreen();
    else if (document.fullscreenEnabled)
      void box.requestFullscreen().catch(() => setHint("当前浏览器无法全屏播放。"));
    else setFullscreen(!fullscreen);
  }
  const notice = indexFailure && <div className="surface-panel px-4 py-3">{indexFailure}</div>;
  if (!last)
    return (
      <div>
        {notice}
        <div className="grid min-h-44 place-items-center rounded-xl bg-zinc-950 px-4 text-center text-sm text-zinc-300">
          <div>
            <Film aria-hidden className="mx-auto mb-2 size-7" />
            {recording ? "正在等待首批可播放的直播片段" : "暂无可播放的本地视频"}
          </div>
        </div>
      </div>
    );
  // 只预载紧邻且连续的归档。沿用相同的 React key 提升预载视频，不跨缺口取片。
  const warm =
    playing &&
    right?.kind === "VIDEO" &&
    right.start_ms === current?.end_ms &&
    (!live || right !== last) &&
    !stream;
  const sources = warm ? [current, right] : [current];
  const action = finished ? "重新播放" : playing ? "暂停" : "播放";
  return (
    <section aria-label="媒体回放" className="space-y-2">
      {notice}
      <div
        ref={frame}
        onPointerMove={wake}
        onPointerDown={wake}
        onFocus={wake}
        className={
          "@container isolate flex items-center justify-center overflow-hidden bg-black text-white " +
          (fullscreen
            ? "fixed inset-0 z-50 h-dvh w-screen"
            : "relative aspect-video max-h-[68vh] min-h-60 w-full rounded-xl")
        }
      >
        {playable &&
          sources.map((span, n) => {
            if (!span?.segment_id || span.end_ms === null) return null;
            const active = n === 0;
            const id = encodeURIComponent(span.segment_id);
            const stop = span.end_ms;
            const local = followSource ? 0 : Math.max(0, (seek.ms - span.start_ms) / 1000);
            return (
              <MediaVideo
                key={span.segment_id + ":" + String(seek.revision)}
                active={active}
                stream={stream}
                follow={followSource}
                startSeconds={local}
                report={reportError}
                url={stream ? base + "/hls/" + id + "/index.m3u8" : base + "/playback/" + id}
                hidden={!active}
                aria-hidden={!active}
                aria-label={active ? "录像播放器" : undefined}
                className="absolute inset-0 size-full object-contain"
                playsInline
                preload={active ? "metadata" : "auto"}
                muted={!active || muted}
                prepare={(video) => {
                  video.muted = muted;
                  video.volume = volume;
                  video.playbackRate = following ? 1 : rate;
                  if (!stream && (!Number.isFinite(video.duration) || local >= video.duration)) {
                    setOutside(true);
                    return;
                  }
                  video.currentTime = followSource
                    ? Math.max(0, (stop - span.start_ms) / 1000 - 36)
                    : local;
                  if (seek.play || followSource) playVideo(video);
                }}
                onPlay={() => {
                  if (active && !following) onReview();
                }}
                onWaiting={() => {
                  if (active) setBuffering(true);
                }}
                onSeeking={() => {
                  if (active) setBuffering(true);
                }}
                onSeeked={() => {
                  if (active) {
                    setBuffering(false);
                    setReloading(false);
                  }
                }}
                onPlaying={() => {
                  if (active) {
                    setReloading(false);
                    setPlaying(true);
                    setBuffering(false);
                    setHint("");
                    wake();
                  }
                }}
                onCanPlay={() => {
                  if (active) {
                    setBuffering(false);
                    setReloading(false);
                  }
                }}
                onPause={(event) => {
                  if (!active || event.currentTarget.ended) return;
                  setPlaying(false);
                  setBuffering(false);
                  if (following) {
                    setDelayed(true);
                    onReview();
                  }
                }}
                onTimeUpdate={(event) => {
                  if (!active) return;
                  const ms = span.start_ms + Math.round(event.currentTarget.currentTime * 1000);
                  setPosition(Math.min(stop, ms));
                }}
                onError={() => {
                  if (active) reportError("视频加载失败，请检查登录状态或文件是否可用。");
                }}
                onEnded={() => {
                  if (!active) return;
                  if (right) {
                    jump(stop, right.kind === "VIDEO" && right.start_ms === stop, true);
                    return;
                  }
                  if (stream) {
                    jump(end, true);
                    return;
                  }
                  setPosition(stop);
                  setPlaying(false);
                  setFinished(true);
                }}
              />
            );
          })}
        {error ? (
          <div className="z-10 mx-4 mb-14 rounded-lg bg-surface p-4">
            <ReadFailure
              name={following ? "直播播放" : "录像播放"}
              message={error}
              retry={following ? reloadLive : () => jump(cursor, true)}
            />
          </div>
        ) : playable ? (
          <button
            type="button"
            className="absolute inset-0 grid place-items-center"
            aria-label={action + "视频"}
            onClick={toggle}
            onDoubleClick={expand}
          >
            {reloading || buffering ? (
              <InlineLoading
                className="rounded-full bg-black/70 px-3 py-1 text-white"
                label={reloading ? "正在重新加载直播流" : "正在缓冲"}
              />
            ) : (
              !playing && (
                <span className="grid size-12 place-items-center rounded-full bg-white/95 text-zinc-700 shadow-lg transition-transform hover:scale-105 @lg:size-16">
                  {finished ? (
                    <RotateCcw className="size-6" />
                  ) : (
                    <Play className="ml-1 size-6 fill-current @lg:size-8" />
                  )}
                </span>
              )
            )}
          </button>
        ) : (
          <div
            role="status"
            className="absolute inset-x-0 top-0 bottom-16 flex flex-col items-center justify-center gap-1 bg-gradient-to-b from-zinc-900 to-black px-2 text-center text-xs tabular-nums @md:gap-2 @md:text-sm"
          >
            <p className="text-sm font-semibold @md:text-lg">
              {outside
                ? "此位置超出片内可播放范围"
                : gap
                  ? "此处" + gapLabel(gap) + "，已停止回放"
                  : current
                    ? "此段录像不可用"
                    : "此处没有已登记录像"}
            </p>
            {current && !outside && (
              <p>
                {clock(current.start_ms, true)} –{" "}
                {current.end_ms === null ? "尚未恢复" : clock(current.end_ms, true)}
              </p>
            )}
            {gap && gap.end_ms !== null && (
              <p className="text-zinc-300">
                {gap.gap_precision === "WALL_CLOCK_ESTIMATE" ? "按本机时钟估算，缺失约" : "缺失"}{" "}
                {gapDuration(gap)}
                {!resume && " · 恢复点暂无可播放录像"}
              </p>
            )}
            <div className="mt-1 flex flex-wrap justify-center gap-1.5">
              {outside && current && (
                <Button size="compact" onClick={() => jump(current.start_ms, false)}>
                  返回本片开头
                </Button>
              )}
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
        {hint && (
          <span role="status" className="absolute top-3 rounded-md bg-black/80 px-3 py-1 text-xs">
            {hint}
          </span>
        )}
        <div
          onPointerEnter={(event) => setOverControls(event.pointerType === "mouse")}
          onPointerLeave={() => setOverControls(false)}
          className={
            "absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/90 via-black/60 to-transparent px-2 pb-1 text-white transition-opacity has-[:focus-visible]:opacity-100 @md:px-4 @md:pb-2 " +
            (idle && playing && !buffering && !overControls ? "pointer-events-none opacity-0" : "")
          }
        >
          <PlaybackRail items={items} end={end} position={cursor} live={!!live} seek={jump} />
          <div className="flex items-center gap-0.5 text-xs tabular-nums @md:gap-2 @md:text-sm">
            <button
              className={iconButton}
              aria-label={action}
              disabled={!playable || !!error}
              onClick={toggle}
            >
              {playing ? (
                <Pause className="fill-current" />
              ) : finished ? (
                <RotateCcw />
              ) : (
                <Play className="fill-current" />
              )}
            </button>
            {live && (
              <button
                type="button"
                className={iconButton}
                aria-label="重新加载直播流"
                title={following ? "重新加载直播流" : "刷新并返回直播"}
                disabled={reloading}
                aria-busy={reloading}
                onClick={reloadLive}
              >
                <RefreshCw
                  aria-hidden
                  className={reloading ? "motion-safe:animate-spin" : undefined}
                />
              </button>
            )}
            <button
              className={cn(iconButton, "hidden @[35rem]:inline-flex")}
              title="后退 10 秒"
              aria-label="后退 10 秒"
              onClick={() => jump(Math.max(0, cursor - 10000), true)}
            >
              <RotateCcw />
            </button>
            <button
              className={cn(iconButton, "hidden @[35rem]:inline-flex")}
              title="前进 10 秒"
              aria-label="前进 10 秒"
              onClick={() => jump(Math.min(end, cursor + 10000), true)}
            >
              <RotateCw />
            </button>
            <div className="group/volume flex shrink-0 items-center">
              <button
                className={iconButton}
                aria-label={muted ? "取消静音" : "静音"}
                onClick={() => setMuted(!muted)}
              >
                {muted ? <VolumeX /> : <Volume2 />}
              </button>
              <input
                type="range"
                min="0"
                max="1"
                step="0.01"
                aria-label="音量"
                className="mr-1 hidden h-1 w-16 cursor-pointer accent-sky-400 @[40rem]:group-focus-within/volume:block @[40rem]:group-hover/volume:block"
                value={muted ? 0 : volume}
                onChange={(event) => {
                  const value = event.currentTarget.valueAsNumber;
                  setMuted(value === 0);
                  if (value > 0) {
                    setVolume(value);
                    const video = frame.current?.querySelector("video");
                    if (video) video.volume = value;
                  }
                }}
              />
            </div>
            <span className="min-w-0 flex-1 whitespace-nowrap @max-[24rem]:text-[11px]">
              {following ? (
                <span
                  className="inline-flex items-center gap-1.5"
                  title="跟随本地可用直播片段，存在延迟"
                >
                  <span className="size-2 rounded-full bg-red-500" />
                  直播中<span className="hidden text-xs text-white/70 @md:inline"> · 本地延迟</span>
                </span>
              ) : (
                <>
                  <span className="sr-only">会话位置 </span>
                  {clock(position)}
                  <span className={cn("text-white/65", live && "@max-[21rem]:hidden")}>
                    {" "}
                    / {clock(end)}
                  </span>
                </>
              )}
            </span>
            {live && !following && (
              <button
                className="inline-flex h-7 shrink-0 items-center gap-1 rounded-full bg-white/15 px-2 hover:bg-white/25"
                onClick={() => jump(end, true)}
              >
                <Radio className="hidden size-4 @md:block" />
                返回直播
              </button>
            )}
            {!following && (
              <select
                className="cursor-pointer appearance-none rounded bg-transparent p-1 text-center hover:bg-white/15 @max-[23rem]:hidden"
                aria-label="播放速度"
                value={rate}
                onChange={(e) => {
                  const speed = Number(e.target.value);
                  setRate(speed);
                  const video = frame.current?.querySelector("video");
                  if (video) video.playbackRate = speed;
                }}
              >
                {[0.5, 0.75, 1, 1.25, 1.5, 2].map((speed) => (
                  <option className="bg-zinc-900" key={speed} value={speed}>
                    {speed === 1 ? "倍速" : String(speed) + "×"}
                  </option>
                ))}
              </select>
            )}
            <button
              className={iconButton}
              aria-label={fullscreen ? "退出全屏" : "全屏"}
              onClick={expand}
            >
              {fullscreen ? <Minimize /> : <Maximize />}
            </button>
          </div>
        </div>
      </div>
      <PlaybackSummary playback={playback} end={end} />
    </section>
  );
}
