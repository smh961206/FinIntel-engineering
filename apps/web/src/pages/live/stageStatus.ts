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

function stageActivity(row: Stage) {
  const title = stageName(row);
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
      tone: "neutral" as const,
      text: title + "等待处理" + (row.pending > 1 ? `（${row.pending} 项）` : ""),
    };
  if (row.reconciling > 0)
    return {
      badge: "待对账",
      tone: "warning" as const,
      text:
        title +
        "调用结果待对账，暂不重发" +
        (row.reconciling > 1 ? `（${row.reconciling} 项）` : ""),
    };
  return null;
}

export function stageCurrentStatus(row: Stage) {
  const activity = stageActivity(row);
  if (activity) return activity;
  const title = stageName(row);
  if (row.unrecovered_failures > 0 && row.state === "SUCCESS")
    return {
      badge: "成功",
      tone: "success" as const,
      text: `${title}成功，仍有 ${row.unrecovered_failures} 项未恢复失败`,
    };
  if (row.state === "FAILED")
    return { badge: "失败", tone: "danger" as const, text: title + "失败" };
  if (row.state === "PARTIAL_SUCCESS")
    return { badge: "部分完成", tone: "warning" as const, text: title + "部分完成" };
  if (row.state === "SUCCESS")
    return { badge: "成功", tone: "success" as const, text: title + "成功" };
  const label = knownState(row.state) ? taskStateLabels[row.state] : row.state;
  return { badge: label, tone: "neutral" as const, text: title + label };
}
