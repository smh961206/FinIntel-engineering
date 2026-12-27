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
  UNAVAILABLE: ["无可用逐字稿", "neutral"],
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

export function summaryTiming(progress: Progress) {
  const seconds = progress.summary_idle_seconds;
  if (progress.summary_state !== "WAITING" || seconds == null) return "";
  const age = seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
  return "距相关任务上次更新 " + age + (seconds >= 90 ? "，可查看任务记录核对进度。" : "。");
}
export function summaryBadge(progress: Progress): { label: string; tone: StatusTone } {
  const reason = progress.summary_wait_reason;
  if (progress.summary_state === "WAITING" && reason) {
    const warning =
      ["RECONCILE", "AUTH", "BUDGET", "RECOVERY"].includes(reason) ||
      (progress.summary_idle_seconds ?? 0) >= 90;
    return { label: reasons[reason], tone: warning ? "warning" : "accent" };
  }
  const [label, tone] = states[progress.summary_state];
  return { label, tone };
}
export function summaryBusy(progress: Progress | null | undefined) {
  return progress?.summary_state === "WAITING" || progress?.summary_state === "PROCESSING";
}
