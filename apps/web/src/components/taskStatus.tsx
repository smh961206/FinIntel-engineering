import type { Task } from "../api/tasks";
import { controlLabels, terminalTaskStates } from "../pages/taskPresentation";
import { StatusBadge } from "./ui/badge";

export const taskStateLabels: Record<Task["state"], string> = {
  PENDING: "等待登记",
  QUEUED: "排队中",
  RUNNING: "运行中",
  WAITING_DEPENDENCY: "等待依赖",
  WAITING_BUDGET: "等待预算",
  WAITING_AUTH: "等待授权",
  RETRY_WAITING: "重试等待",
  PARTIAL_SUCCESS: "部分完成",
  FAILED: "失败",
  CANCELLED: "已取消",
  SUCCESS: "成功",
};

export function TaskStatusBadge({
  state,
  control = "none",
}: {
  state: Task["state"];
  control?: Task["control"];
}) {
  const tone =
    state === "SUCCESS"
      ? "success"
      : state === "FAILED"
        ? "danger"
        : state === "PARTIAL_SUCCESS" || state === "RETRY_WAITING" || state.startsWith("WAITING_")
          ? "warning"
          : state === "RUNNING"
            ? "accent"
            : "neutral";
  const showControl = control !== "none" && !terminalTaskStates.includes(state);
  const label = showControl
    ? `${taskStateLabels[state]} · ${controlLabels[control]}`
    : taskStateLabels[state];
  return <StatusBadge tone={tone}>{label}</StatusBadge>;
}
