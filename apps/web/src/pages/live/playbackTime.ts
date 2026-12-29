import type { ApiSchemas } from "../../api/client";

export function offset(ms: number, precise = false) {
  if (!Number.isFinite(ms) || ms < 0) return "时间未知";
  const seconds = Math.floor(ms / 1000);
  const label = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((value) => String(value).padStart(2, "0"))
    .join(":");
  return precise && ms % 1000 !== 0 ? label + "." + String(ms % 1000).padStart(3, "0") : label;
}

export function gapLabel(span: ApiSchemas["PlaybackSpan"]) {
  if (span.kind !== "GAP") return "录像不可用";
  switch (span.gap_cause) {
    case "DISCONNECT":
      return "断流";
    case "CAPTURE_PAUSE":
      return "录制暂停";
    case "MANUAL_STOP":
      return "手动停录";
    default:
      return "录像缺口";
  }
}

type Span = ApiSchemas["PlaybackSpan"];

const MAX_JOIN_MS = 34;
const MAX_AUDIO_CONTINUOUS_JOIN_MS = 100;
// 本地媒体分片约六秒，预留三个完整片段以跟随可信直播边界。
export const LIVE_SYNC_SECONDS = 18;

function isArchive(span: Span | undefined) {
  return (
    span?.kind === "VIDEO" &&
    !!span.segment_id &&
    span.end_ms !== null &&
    span.end_ms > span.start_ms
  );
}

// 仅在回放视图中衔接两段归档。保留真实片界，定位到间隔内时从后片零点播放。
export function playbackView(source: ApiSchemas["LivePlayback"]) {
  const leading = source.items[0];
  const firstVideo = source.items[1];
  const origin =
    leading?.kind === "GAP" &&
    leading.gap_cause === "CAPTURE_PAUSE" &&
    leading.start_ms === 0 &&
    leading.end_ms !== null &&
    isArchive(firstVideo) &&
    firstVideo?.start_ms === leading.end_ms &&
    source.playback_origin_ms === leading.end_ms
      ? leading.end_ms
      : 0;
  const joins = new Map<number, number>();
  // 首次预检尚未产生媒体就自动重试时，过去会把等待记成 CAPTURE_PAUSE。
  // 它没有中断任何已开始的录像，回放从第一份真实媒体计零；历史场次也按
  // 同一口径兼容。已经出现录像之后的 CAPTURE_PAUSE 仍是真实录制暂停。
  const withoutLeadingWait = origin ? source.items.slice(1) : source.items;
  const items = withoutLeadingWait.filter((span, i, spans) => {
    const before = spans[i - 1];
    const after = spans[i + 1];
    const { start_ms: start, end_ms: end } = span;
    if (
      span.kind !== "GAP" ||
      span.gap_cause !== "UNKNOWN" ||
      span.gap_precision !== "PTS" ||
      end === null ||
      !Number.isSafeInteger(start) ||
      !Number.isSafeInteger(end) ||
      end <= start ||
      // 旧场次沿用 ADR-089。更长的单轨片界必须有后端逐包音频连续证据。
      end - start > (span.audio_continuous === true ? MAX_AUDIO_CONTINUOUS_JOIN_MS : MAX_JOIN_MS) ||
      before?.end_ms !== start ||
      after?.start_ms !== end ||
      !isArchive(before) ||
      !isArchive(after)
    )
      return true;
    // 会话位置为整数毫秒，预载、续播和手动定位共用同一映射。
    for (let ms = start; ms < end; ms++) joins.set(ms, end);
    return false;
  });
  // 仅在本地视图合并可定位的独立窗口，原 API 的 items 仍然只描述归档。
  const review: (Span & { history?: boolean })[] = [...items];
  for (const part of source.history ?? []) {
    review.push({
      kind: "VIDEO",
      segment_id: part.run_id,
      start_ms: part.start_ms,
      end_ms: part.end_ms,
      history: true,
    });
  }
  if (source.history?.length) review.sort((a, b) => a.start_ms - b.start_ms);
  return {
    ...source,
    items: review,
    origin_ms: origin,
    resolve: (ms: number) => joins.get(ms) ?? ms,
  };
}

export type PlaybackView = ReturnType<typeof playbackView>;

export function gapDuration(span: Span) {
  if (span.end_ms === null) return "尚未恢复";
  const ms = span.end_ms - span.start_ms;
  if (ms < 1000) return String(ms) + " 毫秒";
  const seconds = Math.round(ms / 1000);
  const parts = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60];
  return parts
    .map((value, i) =>
      value ? String(value) + " " + (i === 0 ? "小时" : i === 1 ? "分" : "秒") : "",
    )
    .filter(Boolean)
    .join(" ");
}

export function gapDescription(span: Span, origin = 0) {
  const end = span.end_ms === null ? "尚未恢复" : offset(span.end_ms - origin, true);
  const length = span.end_ms === null ? "" : " · " + gapDurationLabel(span);
  return gapLabel(span) + " · " + offset(span.start_ms - origin, true) + " – " + end + length;
}

export function gapDurationLabel(span: Span, detail = false) {
  const duration = gapDuration(span);
  if (span.gap_precision !== "WALL_CLOCK_ESTIMATE") return detail ? "缺失 " + duration : duration;
  if (span.gap_cause === "DISCONNECT") {
    return "续录间隔约 " + duration + (detail ? "，实际漏录时长未知" : "");
  }
  return (detail ? "按本机时钟估算，缺失约 " : "约 ") + duration;
}

type Topic = ApiSchemas["TimelineEntry"];

export function covers(row: Pick<Topic, "start_ms" | "end_ms">, ms: number | null) {
  return (
    ms !== null &&
    row.start_ms !== null &&
    row.end_ms !== null &&
    row.start_ms <= ms &&
    ms < row.end_ms
  );
}

// 播放器索引按会话时间排列。长场次逐行定位时避免反复从头扫描录像。
export function hasVideoAt(playback: PlaybackView | undefined, ms: number | null) {
  if (!playback || ms === null) return false;
  ms = playback.resolve(ms);
  if (playback.media_gaps?.some((gap) => covers(gap, ms))) return false;
  if (playback.live && covers(playback.live, ms)) return true;
  let left = 0;
  let right = playback.items.length;
  while (left < right) {
    const mid = Math.floor((left + right) / 2);
    const span = playback.items[mid];
    if (!span) return false;
    if (ms < span.start_ms) right = mid;
    else if (span.end_ms !== null && ms >= span.end_ms) left = mid + 1;
    else return span.kind === "VIDEO" && !!span.segment_id && span.end_ms !== null;
  }
  return false;
}

// 音轨与画面时钟可能在恢复边界相差数毫秒。只为阅读定位取本行内已核验的
// 首个可播位置，保留原始文字时间和完整录像缺口。手工拖动仍按原位置停住。
export function readingTarget(
  playback: PlaybackView | undefined,
  { start_ms, end_ms }: Pick<Topic, "start_ms" | "end_ms">,
) {
  if (!playback || start_ms === null) return null;
  const gap = playback.media_gaps?.find((item) => covers(item, start_ms));
  if (gap && (gap.gap_precision !== "PTS" || gap.end_ms === null || end_ms === null)) return null;
  const target = playback.resolve(gap?.end_ms ?? start_ms);
  if (end_ms !== null && target >= end_ms) return null;
  return hasVideoAt(playback, target) ? target : null;
}
