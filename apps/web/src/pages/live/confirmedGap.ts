import { hasVideoAt, playbackView } from "./playbackTime";
import type { ApiSchemas } from "../../api/client";

type Span = ApiSchemas["PlaybackSpan"];
type Closed = Span & { end_ms: number };

function ordered(spans: (Span | null | undefined)[]): spans is Closed[] {
  let previous = 0;
  for (const span of spans) {
    if (
      !span ||
      !Number.isSafeInteger(span.start_ms) ||
      span.start_ms < previous ||
      span.end_ms === null ||
      !Number.isSafeInteger(span.end_ms) ||
      span.end_ms <= span.start_ms
    )
      return false;
    previous = span.end_ms;
  }
  return true;
}

export function isDiscontinuity(span: Span) {
  return (
    span.kind === "GAP" &&
    span.end_ms !== null &&
    span.end_ms > span.start_ms &&
    span.segment_id === null &&
    span.gap_cause === "DISCONNECT" &&
    span.gap_precision === "PTS" &&
    !span.audio_continuous
  );
}

/** 仅核验原始会话刻度和归档索引。播放器仍须独立核验实际加载、定位及播放意图。 */
export function confirmedGap(
  playback: ApiSchemas["LivePlayback"],
  start: number,
): { start: number; end: number } | null {
  const { items, media_gaps: inner = [], live, playback_origin_ms: origin = 0 } = playback;
  if (
    playback.media_gap_pending ||
    !Number.isSafeInteger(start) ||
    !Number.isSafeInteger(origin) ||
    origin < 0 ||
    start <= origin ||
    !Array.isArray(items) ||
    !Array.isArray(inner) ||
    !ordered(items) ||
    !ordered(inner)
  )
    return null;
  if (
    live &&
    (!Number.isSafeInteger(live.start_ms) ||
      !Number.isSafeInteger(live.end_ms) ||
      live.start_ms < (items.at(-1)?.end_ms ?? 0) ||
      live.end_ms <= live.start_ms)
  )
    return null;

  const media = inner.find((span) => span.start_ms === start);
  const gap = media ?? items.find((span) => span.start_ms === start && span.kind === "GAP");
  if (!gap || !isDiscontinuity(gap)) return null;
  const end = gap.end_ms;
  // 缺口前一毫秒和恢复点都必须实际落在录像上，不能继续越过第二个缺口。
  if (inner.some((other) => other !== media && other.start_ms <= end && other.end_ms >= start))
    return null;
  let covered = start - 1;
  const ids = new Set<string>();
  for (const span of items) {
    if (span.end_ms <= covered) continue;
    if (span.start_ms > covered) return null;
    // 跨片仅放行命中的显式缺口。片内则要求整个区间被连续的原始归档覆盖。
    if (media || span !== gap) {
      const id = span.segment_id;
      if (
        span.kind !== "VIDEO" ||
        typeof id !== "string" ||
        !id.trim() ||
        ids.has(id) ||
        span.gap_cause != null ||
        span.gap_precision != null ||
        span.audio_continuous
      )
        return null;
      ids.add(id);
    }
    covered = span.end_ms;
    if (covered > end) return { start, end };
  }
  return null;
}

export type GapRequest = {
  sessionId: string;
  start: number;
  end: number;
  side: "before" | "after";
};
export type GapPlayer = (request: GapRequest) => boolean;

export function gapTarget(index: ApiSchemas["LivePlayback"], request: GapRequest) {
  if (index.session_id !== request.sessionId) return null;
  const gap = confirmedGap(index, request.start);
  if (!gap || gap.end !== request.end) return null;
  const playback = playbackView(index);
  if (request.side === "after") return hasVideoAt(playback, gap.end) ? gap.end : null;
  // 最多回看五秒，不跨越另一个缺口、缺片或尚未录到的区间。
  const previous = index.items.find(
    (s) =>
      s.kind === "VIDEO" && s.start_ms < gap.start && s.end_ms !== null && s.end_ms >= gap.start,
  );
  if (!previous) return null;
  let target = Math.max(previous.start_ms, playback.origin_ms, gap.start - 5000);
  for (const item of index.media_gaps ?? []) {
    if (item.end_ms !== null && item.end_ms <= gap.start) target = Math.max(target, item.end_ms);
  }
  return target < gap.start && hasVideoAt(playback, target) ? target : null;
}
