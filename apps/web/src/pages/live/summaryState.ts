import { readableSummary } from "./digestText";
import type { ApiSchemas } from "../../api/client";
import type { StatusTone } from "../../components/ui/badge";
type Progress = ApiSchemas["LiveAnalysisProgress"];
const states = {
  NONE: ["暂无状态", "neutral"],
  WAITING: ["等待处理", "accent"],
  PROCESSING: ["处理中", "accent"],
  PARTIAL: ["已完成", "success"],
  FAILED: ["失败", "danger"],
  READY: ["已完成", "success"],
  CANCELLED: ["已取消", "neutral"],
  UNAVAILABLE: ["总结不可用", "warning"],
} satisfies Record<Progress["summary_state"], [string, StatusTone]>;
const reasons = {
  LIVE: "等待下播",
  ARCHIVE: "等待封存",
  AUDIO: "等待音频",
  TEXT: "等待文字收尾",
  DISPATCH: "等待调度",
  QUEUE: "排队中",
  AUTH: "等待授权",
  BUDGET: "等待预算",
  RETRY: "等待重试",
  DEPENDENCY: "等待前序任务",
  RECONCILE: "待对账",
  RECOVERY: "等待恢复",
  CONTINUE: "等待下一步调度",
} satisfies Record<NonNullable<Progress["summary_wait_reason"]>, string>;
// 旧进度接口仅对已发布报告返回 PARTIAL，任务行的 PARTIAL_SUCCESS 不提供同等证明。
export function summaryPublished(progress: Progress | null | undefined) {
  return progress?.summary_state === "READY" || progress?.summary_state === "PARTIAL";
}

export function summaryReadIssue(
  session: ApiSchemas["LiveSession"],
  report: ApiSchemas["LiveTranscriptSummary"] | null | undefined,
  readFailed: boolean,
) {
  const progress = session.analysis_progress;
  if (!summaryPublished(progress)) return;
  if (readFailed) return "整场总结读取失败，暂时无法核对发布结果。";
  if (report === undefined) return "正在核对本场已发布的整场总结。";
  if (!report) return "暂未读到已发布的下播整场总结。";
  if (report.session_id !== session.id || report.content_id !== session.content_id)
    return "总结与当前场次不匹配。";
  if (progress?.task_id && report.task_id !== progress.task_id)
    return "本场总结发布记录尚未同步，暂时无法核对发布任务。";
  if (report.simulated) return "模拟总结不能确认正式交付。";
  if (!readableSummary(report)) return "报告中暂未读到可展示的总结正文。";
}

// 已发布的版本不可读也会返回 UNAVAILABLE，不能仅凭状态推断缺稿。
export function summaryHasNoTranscript(progress: Progress | null | undefined) {
  return (
    progress?.summary_state === "UNAVAILABLE" && !progress.task_id && progress.transcript_bps === 0
  );
}

export function summaryTiming(progress: Progress, format: "full" | "compact" = "full") {
  const seconds = progress.summary_idle_seconds;
  if (progress.summary_state !== "WAITING" || seconds == null) return "";
  const age = seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
  if (format === "compact")
    return (
      "距上次更新 " + (seconds >= 60 && seconds % 60 === 0 ? String(seconds / 60) + " 分钟" : age)
    );
  return "距相关任务上次更新 " + age + (seconds >= 90 ? "，可查看任务记录核对进度。" : "。");
}
export function summaryBadge(progress: Progress): {
  label: string;
  tone: StatusTone;
  waiting?: boolean;
} {
  if (summaryHasNoTranscript(progress)) return { label: "无可用逐字稿", tone: "neutral" };
  const reason = progress.summary_wait_reason;
  if (progress.summary_state === "WAITING" && reason) {
    const intervention = ["RECONCILE", "AUTH", "BUDGET", "RECOVERY"].includes(reason);
    const warning = intervention || (progress.summary_idle_seconds ?? 0) >= 90;
    return { label: reasons[reason], tone: warning ? "warning" : "accent", waiting: !intervention };
  }
  const [label, tone] = states[progress.summary_state];
  return { label, tone };
}
export function summaryBusy(progress: Progress | null | undefined) {
  return progress?.summary_state === "WAITING" || progress?.summary_state === "PROCESSING";
}
