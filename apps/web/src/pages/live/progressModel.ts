import type { ApiSchemas } from "../../api/client";
import type { StatusTone } from "../../components/ui/badge";
import { summaryBadge } from "./summaryState";
import { offset } from "./playbackTime";
export function coverageLabel(bps: number | null | undefined) {
  return bps == null ? "暂无数据" : (bps / 100).toFixed(2) + "%";
}

export type Stage = ApiSchemas["LiveStageHealth"];
export type Session = ApiSchemas["LiveSession"];
export type Snapshot = ApiSchemas["LiveProcessingSnapshot"];
export const stages = [
  ["live_segment.asr", "转写"],
  ["live_segment.correct", "校对"],
  ["transcript.reading_layout", "分句分段"],
  ["live.topics", "时间轴"],
  ["live.summary", "整场总结"],
] as const;

export const primary = ["completed", "running", "waiting", "failed", "held"] as const;
export const waits = [
  "registering",
  "queued",
  "dependency",
  "retrying",
  "auth",
  "budget",
  "other",
] as const;
export const history = ["executions", "extra", "failures", "restored", "replaced"] as const;
export const labels = {
  total: "当前任务",
  completed: "已完成",
  running: "运行",
  waiting: "等待",
  failed: "未恢复失败",
  held: "待对账",
  cancelled: "已取消",
  checking: "待核对",
  registering: "待登记",
  queued: "排队中",
  dependency: "等待前序",
  retrying: "自动重试",
  auth: "等待授权",
  budget: "等待预算",
  other: "其他等待",
  executions: "累计执行",
  extra: "追加重试",
  failures: "历史失败",
  restored: "已恢复",
  replaced: "已替代",
} as const;
export type Metric = keyof typeof labels;
export function totals(rows: Stage[]) {
  const n = Object.fromEntries(Object.keys(labels).map((k) => [k, 0])) as Record<Metric, number>;
  for (const row of rows) {
    const c = row.counts;
    if (!c) continue;
    for (const k of [
      ...waits,
      "completed",
      "cancelled",
      "checking",
      "executions",
      "replaced",
    ] as const)
      n[k] += c[k];
    n.running += row.running;
    n.waiting += row.pending;
    n.held += row.reconciling;
    n.failed += row.unrecovered_failures - c.checking;
    n.restored += row.failures - row.unrecovered_failures;
    n.failures += row.failures - c.checking;
    n.extra += row.retries;
  }
  n.total = n.completed + n.running + n.waiting + n.held + n.failed + n.checking + n.cancelled;
  return n;
}
export type Numbers = ReturnType<typeof totals>;
type Badge = { label: string; tone: StatusTone; waiting?: boolean };
export function stageBadge(
  session: Session,
  kind: string,
  n: Numbers,
  reportIssue?: string,
): Badge {
  const summary = kind === "live.summary";
  const p = summary && session.analysis_progress;
  if (n.running || (p && p.summary_state === "PROCESSING"))
    return { label: "处理中", tone: "accent" };
  if (n.held || (p && p.summary_wait_reason === "RECONCILE"))
    return { label: "待对账", tone: "warning" };
  if (n.failed || (p && p.summary_state === "FAILED")) return { label: "失败", tone: "danger" };
  if (n.checking || (summary && reportIssue)) return { label: "待核对", tone: "warning" };
  if (p && p.summary_state === "WAITING")
    return { label: summaryBadge(p).label, tone: "warning", waiting: true };
  if (n.waiting) {
    const active = waits.filter((k) => n[k]);
    return {
      label: active.length === 1 && active[0] ? labels[active[0]] : "等待中",
      tone: "warning",
      waiting: true,
    };
  }
  if (summary) {
    if (p && p.summary_state !== "NONE") return summaryBadge(p);
    if (!session.ended_at && session.session_state === "ACTIVE")
      return { label: "待下播", tone: "neutral" };
    if (n.completed) return { label: "待核对", tone: "warning" };
  }
  if (n.completed) return { label: n.restored ? "已恢复" : "已完成", tone: "success" };
  if (n.cancelled) return { label: "已取消", tone: "neutral" };
  return { label: "暂无数据", tone: "neutral" };
}

export function buildStages(session: Session, reportIssue?: string) {
  return stages.map(([kind, title]) => {
    const row = session.stage_health?.find((item) => item.kind === kind);
    const n = totals(row ? [row] : []);
    const badge = stageBadge(session, kind, n, reportIssue);
    const attention = !!(
      n.held ||
      n.failed ||
      n.checking ||
      n.auth ||
      n.budget ||
      badge.tone === "danger" ||
      (badge.tone === "warning" && !badge.waiting) ||
      badge.label === "无可用逐字稿"
    );
    return { kind, title, row, n, badge, attention };
  });
}
const units = (count: number | null | undefined, unit: string) =>
  count == null ? "暂无数据" : String(count) + unit;
function fraction(done: number | null, total: number | null, unit: string) {
  if (done == null || total === 0) return "暂无数据";
  if (total == null) return units(done, unit);
  return String(done) + " / " + String(total) + " " + unit;
}
export function output(data: Snapshot, index: number) {
  return [
    fraction(data.recognized, data.audio_pieces, "片已识别"),
    fraction(data.corrected, data.text_pieces, "片已校对"),
    fraction(data.layout_windows, data.layout_total, "个窗口"),
    units(data.topics, " 个主题"),
  ][index];
}
export function position(session: Session, data: Snapshot, index: number) {
  const p = session.analysis_progress ?? session.processing_media;
  const bps = p && [p.transcript_bps, p.correction_bps, p.reading_bps, p.timeline_bps][index];
  const label = ["正文覆盖", "校对覆盖", "分段覆盖", "引用覆盖"][index];
  if (session.ended_at) return { text: (label ?? "覆盖") + " " + coverageLabel(bps), bps };
  const at = [data.asr_until_ms, data.correct_until_ms, data.layout_until_ms, data.topics_until_ms][
    index
  ];
  const end = data.duration_ms;
  if (at == null || !end || at > end) return { text: "时间依据不足，暂无法计算" };
  return {
    text:
      "处理至 " +
      offset(at) +
      " · " +
      (end === at ? "已跟上" : "落后 " + String(Math.ceil((end - at) / 1000)) + " 秒"),
  };
}

function sample(count: number | null, samples: number | null, all: number | null) {
  return count === null
    ? "暂无数据"
    : units(count, " 处") + (samples !== all ? "（仅统计 " + String(samples) + " 片）" : "");
}
export function results(
  data: Snapshot,
  index: number,
  p: Session["analysis_progress"],
  playable: number | null,
) {
  const duration = (ms: number | null | undefined) => (ms == null ? "暂无数据" : offset(ms, true));
  switch (index) {
    case 0:
      return [
        ["音频时长", duration(data.audio_ms)],
        ["正文时长", duration(data.text_ms)],
        ...(p
          ? [
              ["音频覆盖", coverageLabel(p.audio_bps)],
              ["已识别无文字", duration(p.empty_asr_ms)],
              ["未核验转写", units(p.transcript_gap_count, " 处")],
            ]
          : []),
      ];
    case 1:
      return [
        ["建议修改", sample(data.proposals, data.proposal_samples, data.corrected)],
        ["实际采纳", sample(data.accepted, data.edit_samples, data.corrected)],
        ["保留原文", units(data.unchanged, " 片")],
        ...(p ? [["模型校对覆盖", coverageLabel(p.correction_model_bps)]] : []),
      ];
    case 2:
      return [
        data.sentences === null
          ? ["句子断点", units(data.sentence_breaks, " 个")]
          : ["正式句子", units(data.sentences, " 句")],
        data.paragraphs === null
          ? ["段落断点", units(data.paragraph_breaks, " 个")]
          : ["段落", units(data.paragraphs, " 段")],
        ["待正式排版", units(data.layout_pending, " 片")],
        ["来源不明", units(data.layout_unknown, " 片")],
        ["模拟排版", units(data.layout_simulated, " 片")],
        ...(p
          ? [
              ["模型分段", coverageLabel(p.reading_model_bps)],
              ["原文边界", coverageLabel(p.reading_deterministic_bps)],
              ["系统补偿", coverageLabel(p.reading_fallback_bps)],
            ]
          : []),
      ];
    case 3:
      return [
        ["最新主题", duration(data.latest_topic_ms)],
        ["可定位录像", fraction(playable, data.topics, "个主题")],
        ["逐字稿摘录", units(data.excerpts, " 条")],
        ["已处理窗口", units(data.topic_windows, " 个")],
        ["待更新窗口", units(data.topic_waiting, " 个")],
        ["失败窗口", units(data.topic_failed, " 个")],
      ];
    default:
      return [];
  }
}
