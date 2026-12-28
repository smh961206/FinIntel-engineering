import type { ApiSchemas } from "../../api/client";

export type PlaybackLoop = { start: number; end: number | null };
type Span = ApiSchemas["PlaybackSpan"];

// 和回放使用同一个时间原点和已核验片界，不能把未覆盖时段当成正常续片。
export function canLoop(
  items: Span[],
  gaps: Span[],
  resolve: (ms: number) => number,
  start: number,
  end: number,
) {
  if (end <= start || gaps.some((g) => g.start_ms <= end && (g.end_ms ?? Infinity) > start))
    return false;
  let cursor = start;
  for (const span of items) {
    if (span.end_ms !== null && span.end_ms <= cursor) continue;
    if (span.start_ms > cursor || span.kind !== "VIDEO" || !span.segment_id || span.end_ms === null)
      return false;
    if (span.end_ms > end) return true;
    cursor = resolve(span.end_ms);
  }
  return false;
}
