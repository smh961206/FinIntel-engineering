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

export const MAX_JOIN_MS = 34;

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
  const joins = new Map<number, number>();
  const items = source.items.filter((span, i, spans) => {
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
      end - start > MAX_JOIN_MS ||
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
  return { ...source, items, resolve: (ms: number) => joins.get(ms) ?? ms };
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

export function gapDescription(span: Span) {
  const end = span.end_ms === null ? "尚未恢复" : offset(span.end_ms, true);
  const length =
    span.end_ms === null
      ? ""
      : " · " + (span.gap_precision === "WALL_CLOCK_ESTIMATE" ? "约 " : "") + gapDuration(span);
  return gapLabel(span) + " · " + offset(span.start_ms, true) + " – " + end + length;
}
