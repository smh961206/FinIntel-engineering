import { taskDisplayState } from "../pages/taskGuidance";
import type { Task } from "../api/tasks";
import {
  controlLabels,
  taskStateLabels,
  taskCenterLabels,
  terminalTaskStates,
} from "../pages/taskPresentation";
import { StatusBadge } from "./ui/badge";

export { taskStateLabels };

export function TaskCenterBadge({ task }: { task: Task }) {
  const state = taskDisplayState(task);
  if (
    state === "DELIVERED_PENDING" ||
    state === "MANUALLY_CLOSED" ||
    state === "ARCHIVED" ||
    state === "RECOVERED" ||
    state === "REPLACED"
  )
    return <StatusBadge tone="neutral">{taskCenterLabels[state]}</StatusBadge>;
  if (state === "SOURCE_LOST" || state === "UNDELIVERED")
    return <StatusBadge tone="danger">{taskCenterLabels[state]}</StatusBadge>;
  if (
    state === "RECONCILE" ||
    state === "DELIVERY_PENDING" ||
    state === "BILLING_PENDING" ||
    state === "OTHER_PENDING"
  )
    return <StatusBadge tone="warning">{taskCenterLabels[state]}</StatusBadge>;
  if (state === "SUCCESS")
    return <StatusBadge tone="success">{taskCenterLabels[state]}</StatusBadge>;
  return <TaskStatusBadge state={state} control={task.control} />;
}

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
