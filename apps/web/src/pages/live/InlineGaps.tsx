import { AudioLines, ClockAlert } from "lucide-react";
import type { ReactNode } from "react";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { gapLabel, offset } from "./playbackTime";

type Gap = { start_ms: number; end_ms: number | null; reason: string; emptyAsr?: true };
const reasons: Record<string, string> = {
  ASR_MISSING: "转写缺失",
  AUDIO_MISSING: "音频缺失",
  CORRECTION_MISSING: "尚未校对",
  CAPTURE_PAUSE: "录制暂停",
  DISCONNECT: "断流",
  MEDIA_DISCONTINUITY: "断流",
  MEDIA_GAP: "录像缺口",
  MANUAL_STOP: "手动停录",
  TAIL_UNVERIFIED: "尾段未核验",
};

export function documentGaps(
  timeline: ApiSchemas["Timeline"] | undefined,
  playback?: ApiSchemas["LivePlayback"] & { origin_ms?: number },
  emptyRanges?: ApiSchemas["LiveAnalysisProgress"]["empty_asr_ranges"],
  lines: readonly ApiSchemas["TranscriptSegment"][] = [],
  loadedEnd = Infinity,
) {
  const transcript = new Map<string, Gap>();
  const topics = new Map<string, Gap>();
  const key = (g: Pick<Gap, "start_ms" | "end_ms">) => [g.start_ms, g.end_ms].join("/");
  const origin = playback?.origin_ms ?? 0;
  const verified = (emptyRanges ?? []).filter(
    (span) => span.start_ms >= origin && span.end_ms > span.start_ms,
  );
  for (const span of [...(playback?.items ?? []), ...(playback?.media_gaps ?? [])]) {
    if (span.kind === "GAP") transcript.set(key(span), { ...span, reason: gapLabel(span) });
  }
  for (const gap of timeline?.missing_ranges ?? []) {
    // 回放视图已经去掉首录前的等待区间；时间轴里的同一区间也不能重新
    // 以“录制暂停”出现在阅读区。
    if (gap.end_ms <= origin) continue;
    const id = key(gap);
    const reason = reasons[gap.reason] ?? gap.reason;
    // 旧时间轴可能把相邻两次识别分别标成缺失，新进度已经合并。
    if (
      reason === "转写缺失" &&
      verified.some((span) => span.start_ms <= gap.start_ms && span.end_ms >= gap.end_ms)
    )
      continue;
    const previous = topics.get(id);
    if (!previous) topics.set(id, { ...gap, reason });
    else if (!previous.reason.split("、").includes(reason)) previous.reason += "、" + reason;
    if (["转写缺失", "音频缺失", "录制暂停", "断流", "手动停录"].includes(reason)) {
      const existing = transcript.get(id);
      if (!existing) transcript.set(id, { ...gap, reason });
      else if (!existing.reason.split("、").includes(reason)) existing.reason += "、" + reason;
    }
  }
  // 按起点升序核对分页和补转写，正文优先。旧进度不覆盖后来到达的文字。
  let i = 0;
  for (const span of verified) {
    if (span.end_ms > loadedEnd) continue;
    let line = lines[i];
    while (line && line.end_ms <= span.start_ms) line = lines[++i];
    if (line && line.start_ms < span.end_ms) continue;
    const id = key(span);
    const prior = transcript.get(id);
    if (!prior) {
      transcript.set(id, { ...span, reason: "已识别，未返回文字", emptyAsr: true });
    }
  }
  return { transcript: [...transcript.values()], topics: [...topics.values()] };
}

const recordingReasons = new Set(["断流", "录像缺口", "录制暂停", "手动停录"]);

export function readingListGaps(gaps: Gap[], showEmpty = false) {
  return gaps.flatMap((gap) => {
    if (gap.emptyAsr && !showEmpty) return [];
    const kept = gap.reason.split("、").filter((reason) => !recordingReasons.has(reason));
    return kept.length ? [{ ...gap, reason: kept.join("、") }] : [];
  });
}

export function withGaps<T extends { start_ms: number | null }>(
  rows: readonly T[],
  gaps: Gap[],
  render: (row: T) => ReactNode,
  origin = 0,
  locateEmpty?: (gap: Gap) => (() => void) | undefined,
) {
  if (!gaps.length) return rows.map(render);
  const entries = rows.map((row) => ({ time: row.start_ms ?? Infinity, node: render(row) }));
  for (const gap of gaps) {
    const empty = gap.emptyAsr;
    const locate = empty && locateEmpty?.(gap);
    const Icon = empty ? AudioLines : ClockAlert;
    entries.push({
      time: gap.start_ms,
      node: (
        <div
          key={["gap", gap.start_ms, gap.end_ms].join("/")}
          className={`my-2 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md px-3 py-2 text-xs ${empty ? "bg-surface-muted text-muted select-none" : "bg-warning/10 text-warning"}`}
        >
          <Icon aria-hidden className="size-3.5 shrink-0" />
          <span
            className="tabular-nums"
            title={
              offset(gap.start_ms - origin, true) +
              " – " +
              (gap.end_ms === null ? "尚未恢复" : offset(gap.end_ms - origin, true))
            }
          >
            {offset(gap.start_ms - origin)} –{" "}
            {gap.end_ms === null ? "尚未恢复" : offset(gap.end_ms - origin)}
          </span>
          <span className="break-words">{gap.reason}</span>
          {locate && (
            <Button
              size="compact"
              variant="ghost"
              aria-label={`定位未返回文字的录像 ${offset(gap.start_ms - origin)}`}
              onClick={locate}
              className="ml-auto text-accent pointer-coarse:min-h-11"
            >
              定位录像
            </Button>
          )}
        </div>
      ),
    });
  }
  return entries.sort((a, b) => a.time - b.time).map((entry) => entry.node);
}
