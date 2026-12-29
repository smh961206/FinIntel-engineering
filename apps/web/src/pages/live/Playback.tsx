import {
  useCallback,
  useMemo,
  useLayoutEffect,
  useEffectEvent,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  Headphones,
  Captions,
  CaptionsOff,
  CircleAlert,
  ChevronsDown,
  ChevronsUp,
  SkipForward,
  Film,
  Maximize,
  Minimize,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Volume2,
  VolumeX,
  Radio,
} from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { InlineLoading } from "../../components/ui/skeleton";
import { usePlayerWorkspace } from "./workspacePlayback";
import { confirmedGap, isDiscontinuity } from "./confirmedGap";
import type { GapTransition } from "./GapMode";
import { PlaybackOptions } from "./PlaybackOptions";
import { BookmarkActions } from "./BookmarkActions";
import { canLoop, type PlaybackLoop } from "./playbackLoop";
import type { SyncedBookmarks } from "./useSyncedBookmarks";
import { useBookmarks } from "./useBookmarks";
import { MediaVideo } from "./MediaVideo";
import { markIntentionalPictureInPictureExit } from "./pictureInPicture";
import { playbackArrowTarget, playbackKeyBlocked } from "./playbackKeys";
import { PlaybackRail } from "./PlaybackRail";
import {
  gapDuration,
  gapDurationLabel,
  gapLabel,
  LIVE_SYNC_SECONDS,
  offset as clock,
  type PlaybackView,
} from "./playbackTime";
import { cn } from "../../lib/utils";
import { ReadFailure } from "../../components/ReadFailure";

import type { SubtitleCue } from "./subtitleTracks";
import { SubtitleOverlay } from "./SubtitleOverlay";
import {
  recall,
  recallMutedChoice,
  recallSubtitles,
  remember,
  rememberMutedChoice,
  rememberSubtitles,
} from "./preferences";

type Span = ApiSchemas["PlaybackSpan"] & { history?: boolean };
const rates = [0.5, 1, 1.5, 2, 3];
const iconButton =
  "inline-flex size-8 shrink-0 items-center justify-center rounded-control text-white transition-colors hover:bg-white/15 focus-visible:ring-2 focus-visible:ring-white disabled:opacity-40 pointer-coarse:h-11 [&_svg]:size-[18px]";
const gapSkipButton =
  "mt-1 rounded-full border-transparent bg-amber-300 pointer-coarse:min-h-11 px-4 text-zinc-950 transition-colors hover:bg-amber-200 focus-visible:ring-amber-300 active:bg-amber-400";

function archiveProgramAt(items: readonly Span[], index: number, resolve: (ms: number) => number) {
  const selected = items[index];
  if (
    !selected ||
    selected.history ||
    selected.kind !== "VIDEO" ||
    !selected.segment_id ||
    selected.end_ms === null
  ) {
    return null;
  }
  let first = index;
  let last = index;
  while (first > 0) {
    const previous = items[first - 1];
    const current = items[first];
    if (
      !previous ||
      previous.history ||
      !current ||
      previous.kind !== "VIDEO" ||
      !previous.segment_id ||
      previous.end_ms === null ||
      current.start_ms !== resolve(previous.end_ms)
    ) {
      break;
    }
    first -= 1;
  }
  while (last + 1 < items.length) {
    const current = items[last];
    const following = items[last + 1];
    if (
      !current ||
      !following ||
      following.history ||
      current.end_ms === null ||
      following.kind !== "VIDEO" ||
      !following.segment_id ||
      following.start_ms !== resolve(current.end_ms)
    ) {
      break;
    }
    last += 1;
  }
  return items.slice(first, last + 1);
}

function archiveSessionMs(program: readonly Span[], mediaMs: number) {
  let elapsed = 0;
  for (const span of program) {
    const duration = (span.end_ms ?? span.start_ms) - span.start_ms;
    if (mediaMs < elapsed + duration) {
      return span.start_ms + Math.max(0, Math.round(mediaMs - elapsed));
    }
    elapsed += duration;
  }
  const final = program.at(-1);
  return final?.end_ms ?? final?.start_ms ?? 0;
}

function archiveMediaMs(program: readonly Span[], sessionMs: number) {
  let elapsed = 0;
  for (const span of program) {
    const duration = (span.end_ms ?? span.start_ms) - span.start_ms;
    if (sessionMs < (span.end_ms ?? span.start_ms)) {
      return elapsed + Math.max(0, sessionMs - span.start_ms);
    }
    elapsed += duration;
  }
  return elapsed;
}

function archiveHlsAvailable() {
  if (typeof MediaSource !== "undefined") return true;
  return document.createElement("video").canPlayType("application/vnd.apple.mpegurl") !== "";
}

function mediaSessionOwner(frame: HTMLDivElement | null): HTMLVideoElement | null {
  const video = frame?.querySelector<HTMLVideoElement>("video:not([hidden])");
  if (!video) return null;
  const background = frame?.closest('[data-pip-outlet="background"]');
  const picture = document.pictureInPictureElement;
  if (picture) return picture === video ? video : null;
  return background ? null : video;
}

export type PlayerMode = "normal" | "audio" | "theater";

export function Playback({
  syncedBookmarks,
  mode = "normal",
  changeModeView,
  bookmarkLabel,
  playback,
  topics = [],
  narrow = false,
  title,
  subtitle,
  start,
  startPlaying = false,
  startRevision = 0,
  nextBoundary,
  startMuted = null,
  indexFailure,
  onReview,
  onLive,
  onPosition,
  recording,
  archiveFailed = false,
  archivePending,
  liveConfirmed,
  retrying,
}: {
  syncedBookmarks?: SyncedBookmarks | undefined;
  mode?: PlayerMode;
  changeModeView?: (mode: PlayerMode) => void;
  bookmarkLabel?: (ms: number) => string | undefined;
  title?: string;
  topics?: ApiSchemas["TimelineEntry"][];
  narrow?: boolean;
  subtitle?: SubtitleCue | undefined;
  playback: PlaybackView;
  start: number | null;
  startPlaying?: boolean;
  startRevision?: number;
  nextBoundary?: (ms: number) => number | undefined;
  startMuted?: boolean | null;
  indexFailure?: React.ReactNode;
  onReview: (reason?: "seek") => void;
  onLive: () => void;
  onPosition: (ms: number | null, replaying: boolean, wantsPlay: boolean, muted: boolean) => void;
  recording: boolean;
  archiveFailed?: boolean;
  archivePending: boolean;
  liveConfirmed: boolean;
  retrying: boolean;
}) {
  const { live, session_id, resolve } = playback;
  const audio = mode === "audio";
  const theater = mode === "theater";
  const localBookmarks = useBookmarks(session_id);
  const bookmarks = syncedBookmarks ?? localBookmarks;
  const [loop, setLoop] = useState<PlaybackLoop | null>(null);
  const [loopMessage, setLoopMessage] = useState("");
  const origin = playback.origin_ms;
  const shown = (ms: number, precise = false) => clock(Math.max(0, ms - origin), precise);
  const items: Span[] = live
    ? [
        ...playback.items,
        { kind: "VIDEO", segment_id: live.run_id, start_ms: live.start_ms, end_ms: live.end_ms },
      ]
    : playback.items;
  const last = items.at(-1);
  const end = last?.end_ms ?? last?.start_ms ?? 0;
  // 同一次录制也可能重新起播。旧窗口没有归档索引时，不把此前的时段当成已丢失。
  const windowStart = live && !playback.items.length ? live.start_ms : origin;
  const progressKey = "position." + session_id;
  const [seek, setSeek] = useState(() => {
    const saved = resolve(recall(progressKey, -1));
    const resume =
      !live &&
      !recording &&
      items.some(
        (s) =>
          s.kind === "VIDEO" &&
          s.segment_id &&
          saved >= s.start_ms &&
          s.end_ms !== null &&
          saved < s.end_ms,
      );
    return {
      ms: resolve(
        start ??
          (resume ? saved : undefined) ??
          items.find((s) => s.kind === "VIDEO")?.start_ms ??
          0,
      ),
      play: start !== null && startPlaying,
      revision: 0,
      follow: start === null,
    };
  });
  const [position, setPosition] = useState(() =>
    live && seek.follow ? Math.max(live.start_ms, live.end_ms - LIVE_SYNC_SECONDS * 1000) : seek.ms,
  );
  const [playing, setPlaying] = useState(false);
  const [mutedChoice, setMutedChoice] = useState<boolean | null>(() => recallMutedChoice());
  const [localMuted, setMuted] = useState(
    () => startMuted ?? mutedChoice ?? (!!live && start === null),
  );
  const [volume, setVolume] = useState(() => Math.max(0, Math.min(1, recall("volume", 1))));
  const [preferredRate, setPreferredRate] = useState(() => recall("rate", 1, rates));
  const [caughtUp, setCaughtUp] = useState(false);
  const [buffering, setBuffering] = useState(false);
  const [pendingSeek, setPendingSeek] = useState<"play" | "pause" | null>(() =>
    (live && start === null) || (start !== null && startPlaying) ? "play" : null,
  );
  const wantsPlay = pendingSeek === null ? playing : pendingSeek === "play";
  const [reloading, setReloading] = useState(false);
  const [outside, setOutside] = useState(false);
  const [error, setError] = useState("");
  const playAttempt = useRef(0);
  const pictureAttempt = useRef(0);
  const fullscreenAttempt = useRef(0);
  const reportError = useCallback((message: string) => {
    playAttempt.current++;
    pictureAttempt.current++;
    fullscreenAttempt.current++;
    setPlaying(false);
    setBuffering(false);
    setPendingSeek(null);
    setReloading(false);
    setError(message);
  }, []);
  const [hint, setHint] = useState("");
  const [finished, setFinished] = useState(false);
  const [overControls, setOverControls] = useState(false);
  const [idle, setIdle] = useState(false);
  const [subtitlesEnabled, setSubtitlesEnabled] = useState(recallSubtitles);
  const caption = subtitlesEnabled && (subtitle?.corrected ?? subtitle?.raw);
  const [controlsHeight, setControlsHeight] = useState(0);
  const [focusedControls, setFocusedControls] = useState(false);
  // 直播回看、触屏和分栏可能让控件换行，按实际高度给字幕让位。
  const measureControls = useCallback((node: HTMLDivElement | null) => {
    if (!node || typeof ResizeObserver === "undefined") return;
    const measure = () => setControlsHeight(node.offsetHeight);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const [fullscreen, setFullscreen] = useState(false);
  const [portrait, setPortrait] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [delayed, setDelayed] = useState(false);
  const [pipEpoch, setPipEpoch] = useState(0);
  const frame = useRef<HTMLDivElement>(null);
  // 播放键切换图标时，原指针目标可能已经卸载。直接监听外框的原生离开事件。
  const attachFrame = useCallback((node: HTMLDivElement | null) => {
    frame.current = node;
    if (!node) return;
    const leave = (event: PointerEvent) => {
      if (event.pointerType !== "mouse") return;
      setOverControls(false);
      setIdle(true);
    };
    node.addEventListener("pointerleave", leave);
    return () => {
      node.removeEventListener("pointerleave", leave);
      frame.current = null;
    };
  }, []);
  const rail = useRef<HTMLInputElement>(null);
  const timer = useRef<number | undefined>(undefined);
  const mediaDuration = useRef(0);
  const [clipRetries, setClipRetries] = useState(0);
  const [archiveFallback, setArchiveFallback] = useState<string | null>(null);
  const [automatic, setAutomatic] = useState(() => recall("continuous", 1, [0, 1]) === 1);
  const [transition, setTransition] = useState<GapTransition | null>(null);
  const checking = transition?.phase === "checking" ? transition : null;
  const mediaGaps = playback.media_gaps ?? [];
  const mediaGapAt = (ms: number) =>
    mediaGaps.find((span) => span.start_ms <= ms && span.end_ms !== null && ms < span.end_ms);
  const canLoadAt = (ms: number) =>
    !mediaGapAt(ms) &&
    items.some(
      (span) =>
        span.kind === "VIDEO" &&
        !!span.segment_id &&
        span.end_ms !== null &&
        span.start_ms <= ms &&
        ms < span.end_ms,
    );
  function chooseMuted(next: boolean) {
    workspace.choose(next);
    setMuted(next);
    if (mutedChoice !== next) {
      setMutedChoice(next);
      rememberMutedChoice(next);
    }
  }
  function toggleMuted() {
    chooseMuted(!muted);
  }
  // 录制续接时，播放索引可能先撤下旧窗口，再发布新窗口。保留跟随意图，
  // 但不把用户暂停或已开始的回看带到下一次运行。
  const [source, setSource] = useState({
    history: playback.history,
    run: live?.run_id,
    start: live?.start_ms,
    waiting: retrying && !live,
    failedEnd: null as number | null,
  });
  // HLS 与原生播放器的失败可能只持续一批分片。仅在已发布新媒体时重新跟随，
  // 相同索引的轮询、主动暂停和手动回看不能触发重复加载。
  const retryPublishedWindow =
    !!error &&
    !!live &&
    recording &&
    seek.follow &&
    !delayed &&
    source.failedEnd !== null &&
    live.end_ms > source.failedEnd;
  // 详情可能先于索引停止，也可能在旧窗口已撤回、等待续录时才停止。
  const historyChanged =
    source.history?.length !== playback.history?.length ||
    source.history?.some((h, i) => {
      const next = playback.history?.[i];
      return h.run_id !== next?.run_id || h.start_ms !== next.start_ms || h.end_ms !== next.end_ms;
    });
  const finalizedReview =
    historyChanged &&
    !seek.follow &&
    source.history?.some((h) => h.start_ms <= position && position < h.end_ms) &&
    playback.items.some(
      (item) =>
        !item.history &&
        item.kind === "VIDEO" &&
        item.start_ms <= position &&
        item.end_ms !== null &&
        position < item.end_ms,
    );
  const stoppedWaiting = source.waiting && !recording && !live;
  if (
    finalizedReview ||
    source.run !== live?.run_id ||
    source.start !== live?.start_ms ||
    stoppedWaiting ||
    retryPublishedWindow
  ) {
    setCaughtUp(false);
    const wait = !live && recording && seek.follow && !delayed;
    setSource({
      history: playback.history,
      run: live?.run_id,
      start: live?.start_ms,
      waiting: wait,
      failedEnd: null,
    });
    setReloading(false);
    if (live && seek.follow && !delayed) {
      if (retryPublishedWindow) setSeek({ ...seek, revision: seek.revision + 1 });
      // 默认静音只用于尚未选择过的用户；手动取消静音后重连不覆盖。
      if (mutedChoice !== false) setMuted(true);
      setPosition(Math.max(live.start_ms, live.end_ms - LIVE_SYNC_SECONDS * 1000));
      setOutside(false);
      setFinished(false);
      setError("");
      setHint("");
      setPlaying(false);
      setBuffering(false);
      setPendingSeek("play");
    } else if (
      finalizedReview ||
      (source.start != null && (seek.follow || seek.ms >= source.start)) ||
      (stoppedWaiting && seek.follow)
    ) {
      // 回看旧直播窗口或正常关场时按最后播放位置落到归档。原本就在
      // 归档中回看的播放器不换源，避免打断播放、暂停和画中画。
      // 最后一片不包含右端点。保留显示终点，用片内位置加载重播，
      // 真实尾部缺口和仍在等待续录的窗口不能按播放完成处理。
      const reachedEnd =
        !live &&
        !recording &&
        seek.follow &&
        !delayed &&
        last?.kind === "VIDEO" &&
        !!last.segment_id &&
        end > (source.start ?? 0) &&
        !playback.media_gaps?.some((g) => g.start_ms < end && (g.end_ms ?? end) >= end) &&
        position >= end;
      const ms = reachedEnd ? end - 1 : resolve(position);
      const resume = !reachedEnd && wantsPlay;
      if (reachedEnd) {
        setPosition(end);
        setFinished(true);
        setOutside(false);
      }
      setSeek({
        ...seek,
        ms,
        follow: wait,
        play: resume,
        revision: seek.revision + 1,
      });
      setPendingSeek(canLoadAt(ms) ? (resume ? "play" : "pause") : null);
      setError("");
      setHint("");
      setBuffering(false);
      setPlaying(false);
    }
  } else if (historyChanged) {
    // 其他时段完成归档时不重载当前播放器。
    setSource({ ...source, history: playback.history });
  }
  const waiting = !live && recording && seek.follow && (source.waiting || retrying);
  function stopFollowing() {
    setSeek((old) => ({ ...old, play: false, follow: false }));
    setPendingSeek(null);
    setPlaying(false);
    onReview();
  }
  const followSource = !!live && seek.follow;
  const following = followSource && !delayed;
  const archivedCount = playback.items.length;
  const seekIndex = followSource
    ? items.length - 1
    : items.findIndex((s) => s.start_ms <= seek.ms && (s.end_ms === null || seek.ms < s.end_ms));
  const candidateProgram = useMemo(
    () =>
      seekIndex >= 0 && seekIndex < archivedCount
        ? archiveProgramAt(playback.items, seekIndex, resolve)
        : null,
    [playback.items, archivedCount, seekIndex, resolve],
  );
  const archiveActive =
    !!candidateProgram &&
    candidateProgram.length > 1 &&
    candidateProgram[0]?.segment_id !== archiveFallback &&
    archiveHlsAvailable();
  const archiveProgram = archiveActive ? candidateProgram : null;
  const lookupPosition = archiveActive ? Math.min(position, end - 1) : seek.ms;
  const index = followSource
    ? items.length - 1
    : items.findIndex(
        (s) => s.start_ms <= lookupPosition && (s.end_ms === null || lookupPosition < s.end_ms),
      );
  const current = items[index];
  const stream = !!live && index === items.length - 1;
  const rate = following || (stream && caughtUp) ? 1 : preferredRate;
  useEffect(() => {
    const video = frame.current?.querySelector<HTMLVideoElement>("video:not([hidden])");
    if (video && video.playbackRate !== rate) video.playbackRate = rate;
  }, [rate]);
  const right = items[index + 1];
  // 片内缺口与 VIDEO 重叠。主动定位时停在所选时间，避免解码器自行跳到后续帧。
  const sourceGap = !followSource && current?.kind === "VIDEO" ? mediaGapAt(position) : undefined;
  const gap = current?.kind === "GAP" ? current : sourceGap;
  const beforeWindow = !current && seek.ms < windowStart;
  const resumeAt = gap?.end_ms != null ? resolve(gap.end_ms) : null;
  const skipTo = resumeAt !== null && canLoadAt(resumeAt) ? resumeAt : null;
  const resume =
    !gap &&
    !beforeWindow &&
    items.find((s) => s.kind === "VIDEO" && s.start_ms > (current?.start_ms ?? seek.ms));
  const playable =
    !waiting &&
    !(sourceGap && sourceGap.start_ms <= seek.ms && seek.ms < (sourceGap.end_ms ?? Infinity)) &&
    (archiveActive ||
      (current?.kind === "VIDEO" && current.segment_id && current.end_ms !== null && !outside));
  const workspace = usePlayerWorkspace({
    title: title || "直播详情 · #" + session_id.slice(0, 8),
    localMuted,
    available: !!playable && !gap && !error,
    playing: wantsPlay,
    toggle,
  });
  const { muted } = workspace;
  const base = "/api/v1/live-sessions/" + encodeURIComponent(session_id);
  // 片尾只发起后片加载。进度、文字与续播记录在实际解码通过前都不能越过缺口。
  const cursor = checking?.start ?? (following ? end : position);
  // 文字高亮跟随实际播放位置。直播进度条显示的直播边缘可能领先于画面。
  const readingTime =
    !checking &&
    !gap &&
    playable &&
    current?.kind === "VIDEO" &&
    !error &&
    (!following || playing) &&
    position >= current.start_ms &&
    position < (current.end_ms ?? 0)
      ? position
      : null;
  useEffect(() => {
    onPosition(readingTime, playing && !following, wantsPlay, muted);
  }, [readingTime, playing, following, wantsPlay, muted, onPosition, seek]);
  const scheduleHide = useCallback(() => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setIdle(true), 2600);
  }, []);
  const wake = useCallback(() => {
    setIdle(false);
    scheduleHide();
  }, [scheduleHide]);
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
      setSource((old) => ({ ...old, failedEnd: null }));
      setError("");
      setHint("");
      setPlaying(false);
      setBuffering(false);
      setPendingSeek("play");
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
  function currentVideo(video: HTMLVideoElement) {
    return video.isConnected && !video.hidden && frame.current?.contains(video);
  }
  function playVideo(video: HTMLVideoElement) {
    const attempt = ++playAttempt.current;
    void Promise.resolve(video.play()).catch((error: unknown) => {
      const blocked = !muted && error instanceof DOMException && error.name === "NotAllowedError";
      if (
        attempt === playAttempt.current &&
        currentVideo(video) &&
        !video.error &&
        !(error instanceof DOMException && error.name === "AbortError")
      ) {
        setPendingSeek(null);
        setBuffering(false);
        setReloading(false);
        setHint(blocked ? "浏览器阻止了有声自动播放，请点击播放继续。" : "请点击播放继续。");
      }
    });
  }
  // 只复用已缓冲、可解码的同一归档。直播窗口、缺口确认和错误恢复仍走完整加载。
  function bufferedSeek(target: number, play: boolean) {
    if (
      stream ||
      !current ||
      !playable ||
      gap ||
      error ||
      checking ||
      finished ||
      !canLoadAt(target)
    )
      return false;
    const spans = archiveProgram ?? [current];
    if (!spans.some((s) => s.start_ms <= target && target < (s.end_ms ?? 0))) return false;
    const video = frame.current?.querySelector<HTMLVideoElement>("video:not([hidden])");
    if (!video || video.error || video.ended || video.readyState < 1) return false;
    const seconds = archiveMediaMs(spans, target) / 1000;
    if (!(seconds < video.duration)) return false;
    const ranges = video.buffered;
    for (let i = 0; i < ranges.length; i++) {
      if (seconds < ranges.start(i) || seconds >= ranges.end(i)) continue;
      video.currentTime = seconds;
      const continuing = play && !video.paused && playing;
      setPlaying(continuing);
      setPendingSeek(play && !continuing ? "play" : null);
      if (play && video.paused) playVideo(video);
      if (!play && !video.paused) video.pause();
      setSeek((old) => ({ ...old, ms: target, play, follow: false }));
      return true;
    }
    return false;
  }
  function jump(
    ms: number,
    play = wantsPlay,
    advance: boolean | "gap" = false,
    reload?: "retry" | "audio",
  ) {
    if (loop?.end != null && (ms < loop.start || ms >= loop.end)) setLoop(null);
    setLoopMessage("");
    // 连续归档跨到下一片时保留最近一次提示，显式跳转或再次遇到缺口时撤下。
    if (advance !== true || !play) setTransition(null);
    if (source.failedEnd !== null) setSource((old) => ({ ...old, failedEnd: null }));
    if (reload !== "retry") setClipRetries(0);
    const edge = !!live && ms >= end;
    const target = resolve(Math.max(0, Math.min(ms, last?.end_ms === null ? end : end - 1)));
    if (edge) onLive();
    else onReview(advance ? undefined : "seek");
    setDelayed(false);
    if (reload !== "retry") setCaughtUp(false);
    setReloading(false);
    setPosition(target);
    setBuffering(false);
    setOutside(false);
    setFinished(false);
    setError("");
    setHint("");
    if (!advance && !reload && !edge && bufferedSeek(target, play)) return;
    setPlaying(false);
    setPendingSeek(edge || canLoadAt(target) ? (edge || play ? "play" : "pause") : null);
    setSeek((old) => ({
      ms: target,
      play: edge || play,
      follow: edge,
      revision: old.revision + (advance === true ? 0 : 1),
    }));
  }
  // 逐字稿、主题和诊断定位都交给同一播放头。刷新文稿或更新任务参数不重放旧请求。
  const appliedRevision = useRef(startRevision);
  const applyRequest = useEffectEvent(() => {
    setCollapsed(false);
    wake();
    if (start !== null) jump(start, startPlaying);
  });
  useLayoutEffect(() => {
    if (startRevision === appliedRevision.current) return;
    appliedRevision.current = startRevision;
    applyRequest();
  }, [startRevision]);

  function stopAtGap(failed = false) {
    if (!checking) return;
    jump(checking.start, false, "gap");
    if (failed) setTransition({ ...checking, phase: "failed" });
  }
  function changeMode(next: boolean) {
    if (next === automatic) return;
    stopAtGap();
    setAutomatic(next);
    remember("continuous", next ? 1 : 0);
  }
  const expireCheck = useEffectEvent(() => stopAtGap(true));
  useEffect(() => {
    if (!checking) return;
    const timeout = window.setTimeout(expireCheck, 10000);
    return () => window.clearTimeout(timeout);
  }, [checking]);
  const stillConfirmed = useMemo(
    () => !!transition && confirmedGap(playback, transition.start)?.end === transition.end,
    [playback, transition],
  );
  const invalidCheck =
    checking &&
    (!!error ||
      outside ||
      !!hint ||
      !!indexFailure ||
      archivePending ||
      !playable ||
      stream ||
      gap ||
      current?.segment_id !== checking.segment ||
      !stillConfirmed);
  // 派生索引失效、HLS 拒绝或浏览器拒绝自动播放时，不丢掉原来的缺口。
  useLayoutEffect(() => {
    if (invalidCheck) expireCheck();
  }, [invalidCheck]);

  function tryResume(video: HTMLVideoElement, startMs: number) {
    if (
      !automatic ||
      !playing ||
      !wantsPlay ||
      pendingSeek !== null ||
      stream ||
      buffering ||
      archivePending ||
      indexFailure ||
      video.error ||
      video.seeking
    )
      return false;
    const range = confirmedGap(playback, startMs);
    if (!range) return false;
    const after = playback.items.find(
      (item) =>
        item.kind === "VIDEO" &&
        item.start_ms <= range.end &&
        item.end_ms !== null &&
        item.end_ms > range.end,
    );
    if (!after?.segment_id || !canLoadAt(range.end)) return false;
    // 片内跳转也必须触发一次新的媒体定位，不能复用缺口前的播放头。
    jump(range.end, true, "gap");
    setTransition({ ...range, segment: after.segment_id, phase: "checking" });
    return true;
  }
  function archiveFailure(video: HTMLVideoElement) {
    if (!video.isConnected || video.hidden) return;
    if (checking) return stopAtGap(true);
    const programId = archiveProgram?.[0]?.segment_id;
    if (!archiveActive || !programId) return;
    const ms = resolve(position);
    setArchiveFallback(programId);
    setPlaying(false);
    setBuffering(false);
    setReloading(false);
    setOutside(false);
    setFinished(false);
    setError("");
    setPendingSeek(canLoadAt(ms) ? (wantsPlay ? "play" : "pause") : null);
    setSeek((old) => ({
      ...old,
      ms,
      play: wantsPlay,
      follow: false,
      revision: old.revision + 1,
    }));
  }
  function clipFailure(video: HTMLVideoElement) {
    if (!video.isConnected || video.hidden) return;
    if (checking) return stopAtGap(true);
    if (stream) {
      if (following) setSource((old) => ({ ...old, failedEnd: end }));
      reportError(
        following && recording
          ? "直播源暂不可用，新的直播片段就绪后将自动重试。"
          : "当前直播片段暂不可用，请稍后重试。",
      );
      return;
    }
    // Range 请求暂时失败时，浏览器可能报告网络错误或不支持媒体源。
    // 从当前会话时间重新请求一次，持续错误仍展示明确的手动重试入口。
    if ((video.error?.code === 2 || video.error?.code === 4) && clipRetries === 0) {
      setClipRetries(1);
      jump(cursor, wantsPlay, false, "retry");
      return;
    }
    // 原生错误不提供 HTTP 状态。仅在取得明确的鉴权响应时提示重新登录。
    switch (video.error?.code) {
      case 2:
        reportError("视频加载失败，请检查网络连接后重试。");
        break;
      case 3:
        reportError("视频解码失败，请检查录像文件或更换浏览器。");
        break;
      case 4:
        reportError("视频加载失败，录像暂不可用或浏览器不支持该格式。");
        break;
      default:
        reportError("视频加载失败，请重试。");
    }
  }
  function mediaReady(video: HTMLVideoElement) {
    if (video.seeking) return;
    setBuffering(false);
    setReloading(false);
    setPendingSeek((pending) => (pending === "pause" ? null : pending));
  }
  function toggle() {
    if (checking) return stopAtGap();
    const video = frame.current?.querySelector("video:not([hidden])");
    if (!(video instanceof HTMLVideoElement) || gap || error) return;
    if (!live && seek.follow) setSeek((old) => ({ ...old, follow: false }));
    if (finished) jump(items.find((item) => item.kind === "VIDEO")?.start_ms ?? 0, true);
    else if (pendingSeek !== null) {
      const play = !wantsPlay;
      setSeek((old) => ({ ...old, play }));
      if (play) {
        setPendingSeek("play");
        playVideo(video);
      } else {
        playAttempt.current++;
        const ready = video.readyState >= 2 && !video.seeking;
        setPendingSeek(ready ? null : "pause");
        if (ready) {
          setBuffering(false);
          setReloading(false);
        }
        setPlaying(false);
        video.pause();
        if (following) {
          setDelayed(true);
          onReview();
        }
      }
    } else if (video.paused) playVideo(video);
    else {
      playAttempt.current++;
      video.pause();
    }
  }
  function expand() {
    const box = frame.current;
    if (!box) return;
    const attempt = ++fullscreenAttempt.current;
    const exiting = !!document.fullscreenElement;
    if (!exiting && !document.fullscreenEnabled) {
      setFullscreen(!fullscreen);
      return;
    }
    const change = exiting ? document.exitFullscreen() : box.requestFullscreen();
    void change.catch(() => {
      if (attempt === fullscreenAttempt.current && box === frame.current && box.isConnected)
        setHint(exiting ? "暂时无法退出全屏，请重试。" : "当前浏览器无法全屏播放。");
    });
  }

  useEffect(() => {
    if (live || recording) return;
    if (finished) remember(progressKey, null);
    else if (readingTime !== null) remember(progressKey, readingTime);
  }, [readingTime, live, recording, progressKey, finished]);

  const canReplay = (ms: number) => ms >= windowStart && ms < end && canLoadAt(ms);
  function currentTime() {
    const video = frame.current?.querySelector<HTMLVideoElement>("video:not([hidden])");
    if (!video || !current || video.readyState < 2 || video.seeking || readingTime === null)
      return null;
    const elapsed = Math.round(video.currentTime * 1000);
    const ms = archiveActive
      ? archiveSessionMs(archiveProgram ?? [], elapsed)
      : current.start_ms + elapsed;
    return canReplay(ms) ? ms : null;
  }
  function stepPosition() {
    return following || pendingSeek !== null ? cursor : (currentTime() ?? cursor);
  }
  const keydown = useEffectEvent((e: KeyboardEvent) => {
    if (
      !frame.current ||
      frame.current.closest('[data-pip-outlet="background"]') ||
      playbackKeyBlocked(e)
    )
      return;
    if (e.key === "Escape" && theater && !fullscreen) {
      changeModeView?.("normal");
      return;
    }
    const target = e.target instanceof Element ? e.target : document.activeElement;
    if (
      target !== rail.current &&
      target?.closest(
        'input,textarea,select,[contenteditable],[role="textbox"],[role="combobox"],[role="tab"],[data-reading-panel]',
      )
    )
      return;
    const arrowTarget = playbackArrowTarget(e, stepPosition(), origin, end);
    if (e.shiftKey && arrowTarget === null) return;
    const key = e.key.toLowerCase();
    if (key === " " && (e.repeat || target?.closest("button,a"))) {
      if (e.repeat && !target?.closest("button,a")) e.preventDefault();
      return;
    }
    if (arrowTarget !== null) jump(arrowTarget);
    else if (!e.repeat && key === " " && playable) toggle();
    else if (!e.repeat && key === "f" && !audio) expand();
    else if (!e.repeat && key === "m") toggleMuted();
    else return;
    e.preventDefault();
    wake();
  });
  useEffect(() => {
    const listen = (e: KeyboardEvent) => keydown(e);
    window.addEventListener("keydown", listen);
    return () => window.removeEventListener("keydown", listen);
  }, []);
  useEffect(() => {
    const sync = () => setPipEpoch((value) => value + 1);
    document.addEventListener("enterpictureinpicture", sync, true);
    document.addEventListener("leavepictureinpicture", sync, true);
    return () => {
      document.removeEventListener("enterpictureinpicture", sync, true);
      document.removeEventListener("leavepictureinpicture", sync, true);
    };
  }, []);
  const mediaSeek = useEffectEvent((seekTime: number, fastSeek: boolean) => {
    const advertised = mediaDuration.current;
    const edge = !!live && advertised > 0 && seekTime >= advertised - 0.25;
    if (edge && following && cursor >= end) return;
    if (!edge && fastSeek) return;
    const requested = Math.round(seekTime * 1000);
    jump(edge ? end : Math.max(0, Math.min(requested, end)), true);
  });
  const hasLiveWindow = !!live && end > 0;
  useEffect(() => {
    const session = navigator.mediaSession as MediaSession | undefined;
    if (!session || !hasLiveWindow) return;
    const video = mediaSessionOwner(frame.current);
    if (!video) return;
    const seek = (details: MediaSessionActionDetails) => {
      if (
        details.action === "seekto" &&
        typeof details.seekTime === "number" &&
        Number.isFinite(details.seekTime)
      ) {
        mediaSeek(details.seekTime, details.fastSeek === true);
      }
    };
    try {
      session.setActionHandler("seekto", seek);
    } catch {
      return;
    }
    return () => {
      const current = document.pictureInPictureElement;
      if (current && current !== video) return;
      try {
        session.setActionHandler("seekto", null);
        session.setPositionState();
      } catch {
        /* 浏览器不支持完整 Media Session 时不影响页面播放。 */
      }
      mediaDuration.current = 0;
    };
  }, [hasLiveWindow, pipEpoch]);
  useEffect(() => {
    const session = navigator.mediaSession as MediaSession | undefined;
    if (!session?.setPositionState || !hasLiveWindow || !mediaSessionOwner(frame.current)) return;
    const duration = end / 1000;
    try {
      session.setPositionState({
        duration,
        position: Math.min(duration, Math.max(0, cursor / 1000)),
        playbackRate: rate,
      });
      mediaDuration.current = duration;
    } catch {
      mediaDuration.current = 0;
    }
  }, [cursor, end, hasLiveWindow, pipEpoch, rate]);
  async function picture() {
    const video = frame.current?.querySelector<HTMLVideoElement>("video:not([hidden])");
    if (!video) return;
    const attempt = ++pictureAttempt.current;
    const isCurrent = () => attempt === pictureAttempt.current && currentVideo(video);
    try {
      if (document.pictureInPictureElement === video) {
        markIntentionalPictureInPictureExit(video);
        await document.exitPictureInPicture();
        return;
      }
      const previous = document.pictureInPictureElement;
      if (previous) {
        if (previous instanceof HTMLVideoElement) markIntentionalPictureInPictureExit(previous);
        await document.exitPictureInPicture().catch(() => undefined);
      }
      if (isCurrent()) await video.requestPictureInPicture();
    } catch {
      if (isCurrent()) setHint("暂时无法打开画中画，请先播放视频或检查浏览器权限。");
    }
  }
  const loopEnd = loop?.end;
  const invalidLoop =
    loop &&
    (!canLoadAt(loop.start) ||
      !!indexFailure ||
      !!error ||
      (loopEnd != null && !canLoop(items, mediaGaps, resolve, loop.start, loopEnd)));
  if (invalidLoop) {
    setLoop(null);
    setLoopMessage("所选片段已不可用，已退出循环");
  }
  function selectLoop(ms: number | null) {
    setLoopMessage("");
    if (ms === null) {
      setLoop(null);
      return;
    }
    if (!loop || loop.end !== null) {
      setLoop({ start: ms, end: null });
      return;
    }
    if (ms - loop.start < 500) {
      setLoopMessage("B 点需比 A 点晚至少 0.5 秒");
      return;
    }
    if (!canLoop(items, mediaGaps, resolve, loop.start, ms)) {
      setLoopMessage("区间含断流或不可用录像，请重选 B 点");
      return;
    }
    setLoop({ start: loop.start, end: ms });
    jump(loop.start, true);
  }
  function rewind(video: HTMLVideoElement) {
    if (!loop || !current) return;
    const start = loop.start;
    // 同源原地回绕，避免每次循环重发媒体请求。跨源才重建播放位置。
    if (
      !video.ended &&
      !followSource &&
      ((archiveProgram &&
        archiveProgram.some((s) => s.start_ms <= start && start < (s.end_ms ?? 0))) ||
        (!archiveProgram && start >= current.start_ms && start < (current.end_ms ?? 0)))
    ) {
      video.currentTime =
        (archiveProgram ? archiveMediaMs(archiveProgram, start) : start - current.start_ms) / 1000;
      setPosition(start);
    } else jump(start, true);
  }
  // timeupdate 在后台或高倍速时可能稀疏。只在循环播放时补查解码时钟。
  const checkLoop = useEffectEvent(() => {
    if (loop?.end == null || pendingSeek !== null || !playing || gap || error) return;
    const video = frame.current?.querySelector<HTMLVideoElement>("video:not([hidden])");
    if (!video || video.paused || video.seeking || !current) return;
    const elapsed = Math.round(video.currentTime * 1000);
    const ms = archiveActive
      ? archiveSessionMs(archiveProgram ?? [], elapsed)
      : current.start_ms + elapsed;
    if (ms >= loop.end) rewind(video);
  });
  useEffect(() => {
    if (loopEnd == null || !playing) return;
    const timer = window.setInterval(checkLoop, 40);
    return () => window.clearInterval(timer);
  }, [loopEnd, playing]);
  function updateClock(video: HTMLVideoElement) {
    if (video.seeking || !current || finished || gap || error || checking) return;
    const stop = archiveProgram?.at(-1)?.end_ms ?? current.end_ms;
    if (stop == null) return;
    const mediaMs = Math.round(video.currentTime * 1000);
    const ms = archiveActive
      ? archiveSessionMs(archiveProgram ?? [], mediaMs)
      : current.start_ms + mediaMs;
    if (loopEnd != null && ms >= loopEnd && playing && pendingSeek === null) {
      rewind(video);
      return;
    }
    // 一次解码更新可能越过整个 PTS 空洞。只处理第一处缺失，主动定位不进续播流程。
    const crossed =
      !stream &&
      mediaGaps.find((item) => item.start_ms >= position && item.start_ms <= Math.min(stop, ms));
    if (crossed) {
      if (tryResume(video, crossed.start_ms)) return;
      video.pause();
      setPosition(crossed.start_ms);
      setPlaying(false);
      setBuffering(false);
      setPendingSeek(null);
    } else {
      // 只按当前直播窗口的真实解码位置判断追上。保持当前帧和播放源，避免重载后倒退。
      if (
        stream &&
        recording &&
        !following &&
        playing &&
        wantsPlay &&
        !buffering &&
        rate > 1 &&
        ms > position &&
        ms >= stop - LIVE_SYNC_SECONDS * 1000
      ) {
        video.playbackRate = 1;
        setCaughtUp(true);
      }
      setPosition(Math.min(stop, ms));
    }
  }
  // 原生 timeupdate 在三倍速时可能间隔近一秒的媒体时间。句界和倍速共用计时器，
  // 只补读实际播放头，卡顿时不按墙钟推进文字。
  const checkClock = useEffectEvent(() => {
    const video = frame.current?.querySelector<HTMLVideoElement>("video:not([hidden])");
    if (playing && video && !video.paused && video.readyState >= 2) updateClock(video);
  });
  useEffect(() => {
    if (!playing || readingTime === null || buffering || pendingSeek !== null) return;
    const untilBoundary = (nextBoundary?.(readingTime) ?? Infinity) - readingTime;
    const delay = Math.min(untilBoundary, rate > 1 ? 350 : Infinity) / rate;
    if (delay > 350) return;
    const timer = window.setTimeout(checkClock, Math.max(16, Math.ceil(delay)));
    return () => window.clearTimeout(timer);
  }, [playing, readingTime, nextBoundary, buffering, pendingSeek, rate]);
  const notice = indexFailure && <div className="surface-panel px-4 py-3">{indexFailure}</div>;
  if (!last)
    return (
      <div>
        {notice}
        <section aria-label="媒体回放" className="surface-panel min-w-0 rounded-lg">
          <div className="relative isolate grid aspect-video max-h-[min(68vh,var(--player-limit,68vh))] min-h-[min(15rem,var(--player-limit,15rem))] w-full place-items-center overflow-hidden rounded-[11px] bg-surface px-4 py-6 text-center">
            <div
              aria-hidden
              className="pointer-events-none absolute inset-0 bg-gradient-to-b from-surface via-surface to-surface-muted/75"
            />
            <div
              aria-hidden
              className="pointer-events-none absolute top-1/2 left-1/2 h-32 w-64 max-w-[85%] -translate-x-1/2 -translate-y-1/2 rounded-full bg-accent/10 blur-3xl"
            />
            <div className="relative flex flex-col items-center">
              <div
                aria-hidden
                className="relative mb-3 grid h-14 w-24 place-items-center text-accent"
              >
                <span className="absolute inset-x-5 inset-y-1 -rotate-6 rounded-xl bg-accent/10" />
                <span className="relative grid size-11 place-items-center rounded-lg bg-accent-soft">
                  <Film className="size-6" strokeWidth={1.6} />
                </span>
                <span className="absolute top-1 right-2 size-1.5 rounded-full bg-accent/30" />
                <span className="absolute bottom-2 left-2 size-1 rounded-full bg-accent/40" />
              </div>
              <p className="text-sm font-semibold text-ink">
                {archiveFailed && !indexFailure
                  ? "录像封存失败，回放暂不可用"
                  : waiting
                    ? "正在等待续录片段"
                    : recording
                      ? "正在等待首批可播放的直播片段"
                      : archivePending
                        ? "正在登记已封存的录像"
                        : "暂无可播放的本地视频"}
              </p>
              <p className="mt-1 max-w-64 text-xs leading-5 text-muted">
                {archiveFailed && !indexFailure
                  ? "请查看录制诊断中的封存记录。已核验并登记的片段可在这里回放。"
                  : waiting
                    ? "直播源恢复后将自动跟随。"
                    : recording
                      ? "录制片段生成后，会在这里自动显示。"
                      : archivePending
                        ? "归档就绪后会自动显示回放。"
                        : "当前场次暂无可回看的本地录像。"}
              </p>
              {waiting && (
                <Button size="compact" onClick={stopFollowing}>
                  暂停跟随
                </Button>
              )}
            </div>
          </div>
        </section>
      </div>
    );
  // 预载与续播共用片界判定，沿用相同的 React key 提升预载视频。
  const continuous =
    right?.kind === "VIDEO" &&
    current?.end_ms != null &&
    right.start_ms === resolve(current.end_ms);
  const warm = playing && continuous && (!live || right !== last) && !stream && !archiveActive;
  const sources = warm ? [current, right] : [current];
  const programFirst = archiveActive ? archiveProgram?.[0] : undefined;
  const programLast = archiveActive ? archiveProgram?.at(-1) : undefined;
  const programRight = programLast ? items[items.indexOf(programLast) + 1] : right;
  const renderArchive = !!programFirst?.segment_id && programLast?.end_ms != null;
  const playerSpans: (Span | undefined)[] = renderArchive
    ? [
        {
          kind: "VIDEO",
          segment_id: programFirst.segment_id,
          start_ms: programFirst.start_ms,
          end_ms: programLast.end_ms,
        },
      ]
    : sources;
  function playbackEnded(event: React.SyntheticEvent<HTMLVideoElement>) {
    const stop = playerSpans[0]?.end_ms;
    if (stop == null || gap || error) return;
    if (checking) return stopAtGap(true);
    if (loopEnd != null && stop >= loopEnd) {
      rewind(event.currentTarget);
      return;
    }
    // 片尾不保证收到最后一次 timeupdate，不能漏掉此前未处理的片内缺口。
    const missed = !stream && mediaGaps.find((g) => g.start_ms >= position && g.start_ms < stop);
    if (missed) {
      if (!tryResume(event.currentTarget, missed.start_ms)) jump(missed.start_ms, false, "gap");
      return;
    }
    const next = renderArchive ? programRight : right;
    if (next?.kind === "GAP" && next.start_ms === stop && tryResume(event.currentTarget, stop))
      return;
    if (renderArchive) {
      setPosition(stop);
      if (programRight) {
        const continues = programRight.kind === "VIDEO" && programRight.start_ms === resolve(stop);
        jump(stop, continues, true);
        return;
      }
      setPlaying(false);
      setPendingSeek(null);
      setBuffering(false);
      setFinished(true);
      return;
    }
    if (right) {
      jump(stop, continuous, true);
      return;
    }
    if (stream && following) {
      jump(end, true);
      return;
    }
    setPosition(stop);
    setPlaying(false);
    setPendingSeek(null);
    setBuffering(false);
    setFinished(true);
  }
  function seekCompleted({ currentTarget: video }: React.SyntheticEvent<HTMLVideoElement>) {
    mediaReady(video);
    if (video.readyState >= 2) updateClock(video);
  }
  function playbackStarted({ currentTarget: video }: React.SyntheticEvent<HTMLVideoElement>) {
    if (video.hidden || !current) return;
    playAttempt.current++;
    setReloading(false);
    setBuffering(false);
    setPendingSeek(null);
    if (pendingSeek === "pause" || gap || error) {
      video.pause();
      setPlaying(false);
      return;
    }
    if (checking) {
      const mediaMs = Math.round(video.currentTime * 1000);
      const resumeMs = renderArchive
        ? archiveSessionMs(archiveProgram ?? [], mediaMs)
        : current.start_ms + mediaMs;
      if (
        video.error ||
        video.seeking ||
        !Number.isFinite(resumeMs) ||
        resumeMs < checking.end ||
        resumeMs >= (current.end_ms ?? 0) ||
        // 实测首帧也可能直接越过另一处断流，不能据此确认中间录像可播。
        mediaGaps.some(
          (item) =>
            item.start_ms <= resumeMs && (item.end_ms === null || item.end_ms > checking.end),
        )
      ) {
        video.pause();
        stopAtGap(true);
        return;
      }
      setPosition(resumeMs);
      setTransition({ ...checking, phase: "played" });
    } else if (stream && !video.seeking && !video.error && video.readyState >= 2) {
      // 串流重连后首个 playing 可能先于 timeupdate，解码位置也可能与请求的同步点不同。
      // 进度条仍显示直播边缘，字幕和正文立即跟随真实画面。
      const ms = current.start_ms + Math.round(video.currentTime * 1000);
      if (Number.isSafeInteger(ms) && ms >= current.start_ms && current.end_ms !== null)
        setPosition(Math.min(ms, current.end_ms));
    }
    setPlaying(true);
    setHint("");
    // 首帧、定位和缓冲恢复均会触发 playing。只有用户交互才重新唤起已隐藏的控件。
    scheduleHide();
  }
  const action = finished ? "重新播放" : wantsPlay ? "暂停" : "播放";
  // 收起只改变布局。保留原画面节点、音量、播放意图、进度和缺口处置能力。
  function toggleAudio() {
    if (following) reloadLive();
    else if ((playable && !gap) || error)
      jump(currentTime() ?? position, wantsPlay, false, "audio");
    setCollapsed(false);
    changeModeView?.(audio ? "normal" : "audio");
    wake();
  }
  const collapsible = mode === "normal" && narrow && !fullscreen && !!playable && !gap && !error;
  const compact = (collapsible && collapsed) || (audio && !!playable && !gap && !error);
  const showGapMode =
    !playback.media_gap_pending &&
    !archivePending &&
    (mediaGaps.some(isDiscontinuity) || playback.items.some(isDiscontinuity));
  const gapNotice = showGapMode && stillConfirmed ? transition : null;
  const skipped = gapNotice?.phase === "played" ? gapNotice : null;
  const skippedDuration =
    skipped &&
    gapDuration({
      kind: "GAP",
      segment_id: null,
      start_ms: skipped.start,
      end_ms: skipped.end,
    });
  const loadingLabel = checking
    ? "正在核对后续录像…"
    : reloading
      ? "正在重新加载直播流"
      : "正在缓冲";
  const captionVisible =
    !!caption && !compact && !!playable && !error && !gap && !checking && readingTime !== null;
  const statusPadding = controlsHeight ? { paddingBottom: controlsHeight + 4 } : undefined;
  const controlsHidden =
    !compact && !focusedControls && idle && playing && !buffering && !overControls;
  return (
    <section aria-label="媒体回放" className="surface-panel min-w-0 rounded-lg">
      {workspace.background}
      {notice}
      {archiveFailed &&
        !indexFailure &&
        playback.items.some((item) => item.kind === "VIDEO" && item.segment_id) && (
          <p role="status" className="px-3 py-2 text-xs text-warning">
            录像封存未完成，当前仅可回放已核验片段。请在录制诊断中查看详情。
          </p>
        )}
      <div
        ref={attachFrame}
        onPointerMove={wake}
        onPointerDown={wake}
        onFocus={wake}
        className={
          "@container player-frame isolate flex items-center justify-center overflow-hidden bg-black text-white " +
          (fullscreen
            ? "fixed inset-0 z-50 h-dvh w-screen"
            : theater
              ? "relative h-[min(76dvh,var(--reading-space,76dvh))] min-h-60 w-full rounded-[11px]"
              : compact
                ? "relative w-full flex-col rounded-[11px] pt-14"
                : gap
                  ? "relative w-full rounded-[11px]"
                  : portrait
                    ? narrow
                      ? "relative aspect-[3/4] max-h-[min(44dvh,var(--player-limit,44dvh))] min-h-[min(15rem,var(--player-limit,15rem))] w-full rounded-[11px]"
                      : "relative aspect-[3/4] max-h-[68dvh] min-h-60 w-full rounded-[11px]"
                    : "relative aspect-video max-h-[min(68vh,var(--player-limit,68vh))] min-h-[min(15rem,var(--player-limit,15rem))] w-full rounded-[11px]")
        }
      >
        {playable &&
          playerSpans.map((span, n) => {
            if (!span?.segment_id || span.end_ms === null) return null;
            const active = n === 0;
            const id = encodeURIComponent(span.segment_id);
            const stop = span.end_ms;
            const local = renderArchive
              ? archiveMediaMs(archiveProgram ?? [], seek.ms) / 1000
              : followSource
                ? 0
                : Math.max(0, (seek.ms - span.start_ms) / 1000);
            return (
              <MediaVideo
                key={
                  (audio ? "audio:" : "") +
                  (span.history
                    ? "history:" + String(span.start_ms) + ":"
                    : renderArchive
                      ? "archive:"
                      : "") +
                  span.segment_id +
                  ":" +
                  String(seek.revision) +
                  (stream ? ":" + String(span.start_ms) : "")
                }
                active={active}
                onAspect={setPortrait}
                archiveHls={renderArchive || !!span.history}
                stream={stream}
                follow={followSource}
                startSeconds={local}
                report={reportError}
                onFailure={renderArchive ? archiveFailure : clipFailure}
                url={
                  span.history
                    ? base +
                      "/hls/" +
                      id +
                      "/index.m3u8?history_start_ms=" +
                      String(span.start_ms) +
                      (audio ? "&audio_only=true" : "")
                    : (stream
                        ? base + "/hls/" + id + "/index.m3u8"
                        : renderArchive
                          ? base + "/archive-hls/" + id + "/index.m3u8"
                          : base + "/playback/" + id) + (audio ? "?audio_only=true" : "")
                }
                hidden={!active}
                aria-hidden={!active || compact}
                aria-label={active ? "录像播放器" : undefined}
                className={cn(
                  "absolute inset-0 size-full object-contain",
                  compact && "pointer-events-none opacity-0",
                )}
                playsInline
                preload={active ? "metadata" : "auto"}
                muted={!active || muted}
                prepare={(video) => {
                  video.muted = muted;
                  video.volume = volume;
                  video.playbackRate = rate;
                  if (
                    !stream &&
                    !renderArchive &&
                    (!Number.isFinite(video.duration) || local >= video.duration)
                  ) {
                    setOutside(true);
                    setPendingSeek(null);
                    setBuffering(false);
                    setReloading(false);
                    return;
                  }
                  video.currentTime = followSource
                    ? Math.max(0, (stop - span.start_ms) / 1000 - LIVE_SYNC_SECONDS)
                    : local;
                  if (
                    pendingSeek === "play" ||
                    (pendingSeek === null && (seek.play || followSource))
                  ) {
                    playVideo(video);
                  } else if (video.readyState >= 2 && !video.seeking) {
                    mediaReady(video);
                  }
                }}
                onVolumeChange={(event) => {
                  const video = event.currentTarget;
                  if (!active || video.hidden) return;
                  if (video.muted !== muted) chooseMuted(video.muted);
                }}
                onPlay={() => {
                  if (!active || following) return;
                  if (!live && seek.follow) setSeek((old) => ({ ...old, follow: false }));
                  onReview();
                }}
                onWaiting={() => {
                  if (active) setBuffering(true);
                }}
                onSeeking={() => {
                  if (active) setBuffering(true);
                }}
                onSeeked={active ? seekCompleted : undefined}
                onPlaying={active ? playbackStarted : undefined}
                onCanPlay={(event) => {
                  if (active) mediaReady(event.currentTarget);
                }}
                onPause={(event) => {
                  if (!active || error || event.currentTarget.ended || event.currentTarget.error)
                    return;
                  setPlaying(false);
                  if (pendingSeek !== null) return;
                  setBuffering(false);
                  if (following) {
                    setDelayed(true);
                    onReview();
                  }
                }}
                onTimeUpdate={(event) => {
                  if (active) updateClock(event.currentTarget);
                }}
                onEnded={active ? playbackEnded : undefined}
              />
            );
          })}
        {captionVisible && caption && (
          <SubtitleOverlay text={caption} hidden={controlsHidden} controlsHeight={controlsHeight} />
        )}
        {waiting ? (
          <div role="status" className="z-10 mb-14 space-y-2 px-3 text-center text-sm">
            <p>正在等待续录片段，直播源恢复后将自动跟随。</p>
            <Button size="compact" onClick={stopFollowing}>
              暂停跟随
            </Button>
          </div>
        ) : error ? (
          <div className="z-10 mx-4 mb-14 rounded-lg bg-surface p-4">
            <ReadFailure
              name={following ? "直播播放" : "录像播放"}
              message={error}
              retry={following ? reloadLive : () => jump(cursor, true)}
            />
          </div>
        ) : gap ? (
          <div
            role="status"
            style={statusPadding}
            className={cn(
              "flex w-full flex-col items-center justify-center gap-1 bg-gradient-to-b from-zinc-900 to-black px-3 pt-14 pb-24 text-center text-xs tabular-nums @min-[32rem]:pb-16 @md:gap-2",
              // 普通缺口页至少保留原画幅，内容较高时撑开，给顶部操作和底部进度条留位。
              theater || fullscreen ? "min-h-full" : "min-h-[clamp(15rem,56.25cqw,68vh)]",
            )}
          >
            <p className="flex items-center gap-2 text-sm font-medium @md:text-base">
              <CircleAlert aria-hidden className="size-4 text-amber-400 @md:size-5" />
              {sourceGap ? "此处漏录" : "此处" + gapLabel(gap) + "，已停止回放"}
            </p>
            <p className="text-zinc-200 @md:text-sm">
              {shown(gap.start_ms, true)} –{" "}
              {gap.end_ms === null ? "尚未恢复" : shown(gap.end_ms, true)}
            </p>
            {gap.end_ms !== null && (
              <p className="text-zinc-400">
                {gapDurationLabel(gap, true)}
                {skipTo === null && " · 恢复点暂无可播放录像"}
              </p>
            )}
            {gapNotice?.phase === "failed" && (
              <p className="text-amber-300">后续录像未能播放，已停在缺口。</p>
            )}
            {skipTo !== null && (
              <Button
                size="compact"
                className={gapSkipButton}
                aria-label={"跳过缺口 · " + shown(skipTo, true)}
                title={"从 " + shown(skipTo, true) + " 继续播放"}
                onClick={() => jump(skipTo, true)}
              >
                <SkipForward aria-hidden className="size-3.5 fill-current" />
                跳过缺口
              </Button>
            )}
          </div>
        ) : compact ? (
          (checking || reloading || buffering || pendingSeek !== null) && (
            <InlineLoading className="text-white" label={loadingLabel} />
          )
        ) : playable ? (
          <button
            type="button"
            className="absolute inset-0 grid place-items-center"
            aria-label={action + "视频"}
            onClick={toggle}
            onDoubleClick={expand}
          >
            {checking || reloading || buffering || pendingSeek !== null ? (
              <InlineLoading
                className="rounded-full bg-black/70 px-3 py-1 text-white"
                label={loadingLabel}
              />
            ) : (
              !playing && (
                <span
                  className={cn(
                    "grid size-11 place-items-center rounded-full border border-white/30 bg-black/55 text-white shadow-md backdrop-blur-sm transition-colors hover:bg-black/70 @lg:size-12",
                    caption && "@max-[42rem]:hidden",
                  )}
                >
                  {finished ? (
                    <RotateCcw className="size-5" />
                  ) : (
                    <Play className="ml-0.5 size-5 fill-current @lg:size-6" />
                  )}
                </span>
              )
            )}
          </button>
        ) : (
          <div
            role="status"
            style={statusPadding}
            className="absolute inset-0 flex flex-col items-center justify-center gap-1 bg-gradient-to-b from-zinc-900 to-black px-3 pb-24 text-center text-xs tabular-nums @min-[32rem]:pb-16 @md:gap-2"
          >
            <p className="flex items-center gap-2 text-sm font-medium @md:text-base">
              <CircleAlert aria-hidden className="size-4 text-amber-400 @md:size-5" />
              {!current && playback.history?.length && playback.media_gap_pending
                ? "此处录像仍在核验，稍后可重试"
                : beforeWindow
                  ? "此前片段暂不可回看"
                  : outside
                    ? "此位置超出片内可播放范围"
                    : current
                      ? "此段录像不可用"
                      : "此处没有已登记录像"}
            </p>
            {current && !outside && (
              <p className="text-zinc-200 @md:text-sm">
                {shown(current.start_ms, true)} –{" "}
                {current.end_ms === null ? "尚未恢复" : shown(current.end_ms, true)}
              </p>
            )}
            {current && !outside && current.end_ms !== null && (
              <p className="text-zinc-400">缺失 {gapDuration(current)}</p>
            )}
            <div className="mt-1 flex flex-wrap justify-center gap-2">
              {outside && current && (
                <Button
                  size="compact"
                  className="border-white/20 bg-white/5 text-white hover:border-white/40 hover:bg-white/15"
                  onClick={() => jump(current.start_ms, false)}
                >
                  返回本片开头
                </Button>
              )}
              {resume && (
                <Button
                  size="compact"
                  className={gapSkipButton}
                  aria-label={"跳过缺口 · " + shown(resume.start_ms, true)}
                  title={"从 " + shown(resume.start_ms, true) + " 继续播放"}
                  onClick={() => jump(resume.start_ms, true)}
                >
                  <SkipForward aria-hidden className="size-3.5 fill-current" />
                  跳过缺口
                </Button>
              )}
            </div>
          </div>
        )}
        <div
          className={cn(
            "player-actions pointer-events-none absolute inset-x-2 @max-[20rem]:inset-x-1 @max-[20rem]:gap-0.5 @max-[32rem]:top-1 top-2 flex items-center gap-1 text-xs transition-opacity [&>*]:pointer-events-auto",
            controlsHidden &&
              "opacity-0 has-[:focus-visible]:opacity-100 has-[[data-state=open]]:opacity-100 [&:not(:has([data-state=open],:focus-visible))>*]:pointer-events-none",
          )}
        >
          {collapsible && (
            <button
              type="button"
              aria-expanded={!compact}
              title={compact ? "展开画面" : "收起画面，保留声音和播放控制"}
              className="inline-flex min-h-11 min-w-8 shrink-0 items-center justify-center gap-1 rounded-control bg-black/70 px-2 text-white hover:bg-black/90"
              onClick={() => {
                setCollapsed(!compact);
                wake();
              }}
            >
              {compact ? (
                <ChevronsDown aria-hidden className="size-4" />
              ) : (
                <ChevronsUp aria-hidden className="size-4" />
              )}
              <span className="@max-[36rem]:sr-only">{compact ? "展开画面" : "收起画面"}</span>
            </button>
          )}
          {skipped && skippedDuration && (
            <button
              type="button"
              aria-label="回看缺口"
              title={
                "已略过 " +
                skippedDuration +
                "，回到 " +
                shown(skipped.start, true) +
                " 查看原始缺口"
              }
              className="inline-flex min-h-8 min-w-0 flex-wrap items-center justify-center gap-x-2 rounded-control bg-black/75 px-2 text-white hover:bg-black/90 @max-[24rem]:px-0.5 @max-[24rem]:text-[11px] pointer-coarse:min-h-11"
              onClick={() => jump(skipped.start, false)}
            >
              <span role="status" className="@max-[24rem]:leading-3.5">
                已略过{" "}
                {skipped.end - skipped.start >= 60000 ? (
                  <>
                    <span className="@max-[24rem]:hidden">{skippedDuration}</span>
                    <span className="hidden @max-[24rem]:block">
                      {clock(skipped.end - skipped.start)}
                    </span>
                  </>
                ) : (
                  skippedDuration
                )}
              </span>
              <span className="shrink-0 text-sky-300">回看缺口</span>
            </button>
          )}
          <div className="ml-auto flex shrink-0 items-center rounded-full bg-black/65 p-0.5 text-white shadow-sm ring-1 ring-inset ring-white/15">
            {changeModeView && !fullscreen && (
              <button
                type="button"
                className="inline-flex h-9 min-w-9 items-center justify-center gap-1 rounded-full px-2 hover:bg-white/15 aria-pressed:bg-white/10 aria-pressed:text-sky-300 disabled:opacity-40 pointer-coarse:h-11 pointer-coarse:min-w-11"
                title={audio ? "恢复视频" : "纯音频，仅传输声音"}
                aria-label={audio ? "恢复视频" : "纯音频"}
                aria-pressed={audio}
                disabled={!audio && (!playable || !!gap || !!checking || !!error)}
                onClick={toggleAudio}
              >
                <Headphones aria-hidden className="size-[18px]" />
                {audio && <span className="@max-[22rem]:sr-only">恢复视频</span>}
              </button>
            )}
            <BookmarkActions
              bookmarks={bookmarks}
              sync={syncedBookmarks}
              loop={loop}
              loopMessage={loopMessage}
              selectLoop={selectLoop}
              position={pendingSeek === null && !finished ? readingTime : null}
              current={currentTime}
              available={canReplay}
              format={shown}
              label={(ms) => bookmarkLabel?.(ms)}
              jump={(ms) => jump(ms, true)}
              fullscreen={fullscreen}
            />
            <PlaybackOptions
              compact={compact}
              captionVisible={captionVisible}
              theater={theater}
              toggleTheater={
                changeModeView && !audio && !fullscreen
                  ? () => {
                      setCollapsed(false);
                      changeModeView(theater ? "normal" : "theater");
                      wake();
                    }
                  : null
              }
              picture={
                !audio && document.pictureInPictureEnabled && playable ? () => void picture() : null
              }
              background={workspace.enabled}
              toggleBackground={workspace.toggleBackground}
              gapMode={showGapMode ? { automatic, change: changeMode } : null}
            />
          </div>
        </div>
        {hint && (
          <span
            role="status"
            className={cn(
              "rounded-md bg-black/80 px-3 py-1 text-xs",
              !compact && "absolute left-2 max-w-[calc(100%-8rem)]",
              !compact && "top-14",
            )}
          >
            {hint}
          </span>
        )}
        <div
          ref={measureControls}
          onFocusCapture={(event) => setFocusedControls(event.target.matches(":focus-visible"))}
          onBlurCapture={() => setFocusedControls(false)}
          onPointerEnter={(event) => setOverControls(event.pointerType === "mouse")}
          onPointerLeave={() => setOverControls(false)}
          className={cn(
            "player-controls bg-gradient-to-t from-black/85 via-black/55 to-transparent px-2 pb-1 text-white transition-opacity has-[:focus-visible]:opacity-100 @md:px-4 @md:pb-2",
            compact ? "relative w-full" : "absolute inset-x-0 bottom-0",
            controlsHidden && "pointer-events-none opacity-0",
          )}
        >
          <PlaybackRail
            bookmarks={bookmarks.marks.filter(canReplay)}
            loop={loop}
            previewBase={
              audio ||
              compact ||
              indexFailure ||
              error ||
              archivePending ||
              playback.media_gap_pending
                ? undefined
                : base
            }
            captionVisible={captionVisible}
            idle={idle}
            topics={topics}
            ref={rail}
            items={[...items, ...mediaGaps]}
            end={end}
            origin={origin}
            windowStart={windowStart}
            position={cursor}
            stepPosition={stepPosition}
            live={!!live}
            seek={jump}
          />
          <div
            className={cn(
              "flex items-center gap-0.5 @max-[32rem]:flex-wrap text-xs tabular-nums @md:gap-2 @md:text-sm @max-[20rem]:[&_.size-8]:w-7",
              live && !following && "@max-[38rem]:flex-wrap",
            )}
          >
            <button
              className={iconButton}
              aria-label={action}
              title={action + "（空格）"}
              disabled={!playable || !!error || !!gap}
              onClick={toggle}
            >
              {wantsPlay ? (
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
            <div
              className={cn(
                "flex min-w-0 flex-1 items-center gap-2 whitespace-nowrap @max-[32rem]:order-first @max-[32rem]:flex-none @max-[32rem]:basis-full @max-[32rem]:justify-between @max-[24rem]:text-[11px]",
                live &&
                  !following &&
                  "@max-[38rem]:order-first @max-[38rem]:flex-none @max-[38rem]:basis-full @max-[38rem]:justify-between",
              )}
            >
              <span>
                {following ? (
                  <span
                    className="inline-flex items-center gap-1.5"
                    title={
                      playing
                        ? `距本地可播放边界约 ${Math.max(0, Math.round((end - position) / 1000))} 秒`
                        : "跟随本地可用直播片段，存在延迟"
                    }
                  >
                    {liveConfirmed && <span className="size-2 rounded-full bg-recording" />}
                    {liveConfirmed ? "直播中" : "跟随本地片段"}
                    <span className="hidden text-xs text-white/70 @md:inline"> · 本地延迟</span>
                  </span>
                ) : (
                  <>
                    <span className="sr-only">会话位置 </span>
                    {shown(cursor)}
                    <span className={cn("text-white/65", live && "@max-[21rem]:hidden")}>
                      {" "}
                      / {shown(end)}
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
            </div>
            {!audio && (
              <button
                type="button"
                aria-label="字幕"
                aria-pressed={subtitlesEnabled}
                title={subtitlesEnabled ? "关闭字幕" : "开启字幕"}
                className={cn(
                  iconButton,
                  "transition-colors aria-pressed:text-sky-300 pointer-coarse:min-h-11 pointer-coarse:min-w-11",
                )}
                onClick={() => {
                  setSubtitlesEnabled(!subtitlesEnabled);
                  rememberSubtitles(!subtitlesEnabled);
                }}
              >
                {subtitlesEnabled ? <Captions aria-hidden /> : <CaptionsOff aria-hidden />}
              </button>
            )}
            <div className="ml-auto flex shrink-0 items-center gap-0.5 @md:gap-2">
              <div className="flex shrink-0 items-center">
                <button
                  className={iconButton}
                  title="静音 / 取消静音（M）"
                  aria-label={muted ? "取消静音" : "静音"}
                  onClick={toggleMuted}
                >
                  {muted ? <VolumeX /> : <Volume2 />}
                </button>
                <input
                  type="range"
                  min="0"
                  max="1"
                  step="0.01"
                  aria-label="音量"
                  aria-valuetext={muted ? "0%（已静音）" : `${Math.round(volume * 100)}%`}
                  className="player-volume mr-1 h-8 w-14 shrink-0 cursor-pointer @max-[20rem]:w-11 @md:w-20"
                  style={{ backgroundSize: `${muted ? 0 : volume * 100}% 4px, 100% 4px` }}
                  value={muted ? 0 : volume}
                  onChange={(event) => {
                    const value = event.currentTarget.valueAsNumber;
                    chooseMuted(value === 0);
                    if (value > 0) {
                      setVolume(value);
                      remember("volume", value);
                      const video = frame.current?.querySelector("video");
                      if (video) video.volume = value;
                    }
                  }}
                />
              </div>
              {!following && (
                <select
                  className="h-8 w-12 shrink-0 cursor-pointer appearance-none rounded-control bg-transparent p-1 text-center text-xs font-medium hover:bg-white/15 @md:w-14 pointer-coarse:min-h-11"
                  aria-label="播放速度"
                  value={rate}
                  onChange={(e) => {
                    const speed = Number(e.target.value);
                    if (!rates.includes(speed)) return;
                    setCaughtUp(false);
                    setPreferredRate(speed);
                    remember("rate", speed);
                  }}
                >
                  {rates.map((speed) => (
                    <option className="bg-zinc-900" key={speed} value={speed}>
                      {speed === 1 ? "倍速" : String(speed) + "×"}
                    </option>
                  ))}
                </select>
              )}
              {!audio && (
                <button
                  className={iconButton}
                  title="全屏 / 退出全屏（F）"
                  aria-label={fullscreen ? "退出全屏" : "全屏"}
                  onClick={expand}
                >
                  {fullscreen ? <Minimize /> : <Maximize />}
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
