import { summaryBusy } from "./summaryState";
import type { ApiSchemas } from "../../api/client";
import type { Task } from "../../api/tasks";
import { taskStateLabels } from "../../components/taskStatus";
import { taskTitle } from "../taskPresentation";
type Stage = ApiSchemas["LiveStageHealth"];
export function stageName(row: Stage) {
  const title = taskTitle(row.kind);
  return title === row.kind ? row.stage || row.kind : title;
}

function knownState(state: string): state is Task["state"] {
  return Object.hasOwn(taskStateLabels, state);
}

export function stageFailed(row: Stage) {
  // state 来自最近更新的任务，已恢复的失败仍可能最后更新。
  return row.unrecovered_failures > 0 || (row.state === "FAILED" && row.failures === 0);
}

export function failedGroups(session: ApiSchemas["LiveSession"]) {
  return (session.task_groups ?? []).filter(
    (group) =>
      group.state === "FAILED" && !session.stage_health?.some((row) => row.kind === group.kind),
  );
}

function stageActivity(row: Stage) {
  const title = stageName(row);
  if (row.reconciling > 0)
    return {
      badge: "待对账",
      tone: "warning" as const,
      text:
        title +
        "调用结果待对账，暂不重发" +
        (row.reconciling > 1 ? `（${row.reconciling} 项）` : ""),
    };
  if (row.running > 0) {
    const extra = row.pending > 0 ? `，另有 ${row.pending} 项等待处理` : "";
    return {
      badge: "处理中",
      tone: "accent" as const,
      text: title + "处理中" + (row.running > 1 ? `（${row.running} 项）` : "") + extra,
    };
  }
  if (row.pending > 0)
    return {
      badge: "等待处理",
      tone: "warning" as const,
      text: title + "等待处理" + (row.pending > 1 ? `（${row.pending} 项）` : ""),
    };
  return null;
}

export function stageCurrentStatus(row: Stage) {
  const activity = stageActivity(row);
  if (activity) return activity;
  const title = stageName(row);
  if (stageFailed(row)) return { badge: "失败", tone: "danger" as const, text: title + "失败" };
  if (row.state === "PARTIAL_SUCCESS" || (row.kind === "live.summary" && row.state === "SUCCESS"))
    return { badge: "待核对", tone: "warning" as const, text: title + "交付结果待核对" };
  if (row.state === "SUCCESS" || row.state === "FAILED")
    return { badge: "已完成", tone: "success" as const, text: title + "成功" };
  const label = knownState(row.state) ? taskStateLabels[row.state] : row.state;
  return { badge: label, tone: "neutral" as const, text: title + label };
}

export function sessionTasksRunning(session: ApiSchemas["LiveSession"]) {
  return (
    !!session.stage_health?.some((row) => row.running > 0) ||
    !!session.task_groups?.some((group) => group.state === "RUNNING") ||
    session.analysis_progress?.summary_state === "PROCESSING"
  );
}

export function sessionTasksActive(session: ApiSchemas["LiveSession"]) {
  return (
    !!session.stage_health?.some(
      (row) => row.running > 0 || (row.kind !== "live.summary" && row.pending > 0),
    ) ||
    !!session.task_groups?.some(
      (group) => group.state === "PENDING" || group.state === "RUNNING",
    ) ||
    session.analysis_progress?.summary_state === "PROCESSING"
  );
}

export function canReprocess(session: ApiSchemas["LiveSession"]) {
  return (
    session.session_state === "CLOSED" &&
    !!session.ended_at &&
    !!session.recorded_ms &&
    session.recording_state !== "NOT_RECORDED"
  );
}

export function reprocessBusy(session: ApiSchemas["LiveSession"]) {
  return !!(
    sessionTasksActive(session) ||
    summaryBusy(session.analysis_progress) ||
    session.stage_health?.some((row) => row.pending > 0) ||
    session.task_groups?.some((group) => ["QUEUED", "RETRY_WAITING"].includes(group.state))
  );
}
