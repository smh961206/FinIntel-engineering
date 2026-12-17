import type { Task } from "../api/tasks";

export const controlLabels = {
  none: "—",
  pause_requested: "暂停中",
  paused: "已暂停",
  cancel_requested: "取消中",
} satisfies Record<Task["control"], string>;

export function taskTitle(kind: string) {
  if (kind === "runtime.fake") return "运行时模拟任务";
  if (kind === "ai.fake") return "AI 模拟任务";
  return kind;
}

export function taskPlatform(kind: string) {
  const parts = kind.toLowerCase().split(/[.:/_-]/);
  const bili = parts.includes("bilibili") || parts.includes("b站");
  const douyin = parts.includes("douyin") || parts.includes("抖音");
  if (bili === douyin) return null;
  return bili ? "bilibili" : "douyin";
}
