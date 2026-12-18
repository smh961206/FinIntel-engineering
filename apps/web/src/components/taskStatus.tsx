import {
  AlertCircle,
  CheckCircle2,
  CircleDashed,
  CircleStop,
  LoaderCircle,
  Pause,
} from "lucide-react";

import type { Task } from "../api/tasks";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";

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

export const terminalTaskStates: readonly Task["state"][] = [
  "SUCCESS",
  "PARTIAL_SUCCESS",
  "FAILED",
  "CANCELLED",
];

export function TaskStatusBadge({ state }: { state: Task["state"] }) {
  const Icon =
    state === "SUCCESS"
      ? CheckCircle2
      : state === "FAILED"
        ? AlertCircle
        : state === "CANCELLED"
          ? CircleStop
          : state === "RUNNING"
            ? LoaderCircle
            : state === "WAITING_DEPENDENCY"
              ? Pause
              : CircleDashed;
  return (
    <Badge
      className={cn(
        state === "SUCCESS" && "border-success/30 text-success",
        (state === "FAILED" || state === "PARTIAL_SUCCESS") && "border-danger/30 text-danger",
        state === "RUNNING" && "border-accent/30 text-accent",
      )}
    >
      <Icon
        aria-hidden="true"
        className={cn("size-3", state === "RUNNING" && "motion-safe:animate-spin")}
      />
      {taskStateLabels[state]}
    </Badge>
  );
}
