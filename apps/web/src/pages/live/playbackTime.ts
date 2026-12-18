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
