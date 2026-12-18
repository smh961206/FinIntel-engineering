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
