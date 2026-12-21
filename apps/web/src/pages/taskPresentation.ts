import type { Task } from "../api/tasks";

export const controlLabels = {
  none: "—",
  pause_requested: "暂停中",
  paused: "已暂停",
  cancel_requested: "取消中",
} satisfies Record<Task["control"], string>;

const taskKinds: Record<string, string> = {
  "runtime.fake": "运行时模拟任务",
  "ai.fake": "AI 模拟任务",
  "live_segment.asr": "直播音频转写",
  "live_segment.correct": "直播逐字稿校对",
  "live_segment.classify_entities": "财经实体识别",
  "transcript.reading_layout": "逐字稿语义分段",
  "timeline.delta": "直播主题时间轴更新",
  "live.partial_report": "直播阶段报告生成",
  "live.partial_report.index": "直播报告索引",
};

export function taskTitle(kind: string) {
  return taskKinds[kind] ?? kind;
}

export function taskSource(task: Task) {
  const platform = task.context?.platform ?? taskPlatform(task.kind);
  return [
    platform === "bilibili" ? "B站" : platform === "douyin" ? "抖音" : null,
    task.context?.creator_name,
  ]
    .filter(Boolean)
    .join(" · ");
}

export function sameTaskContext(previous: Task | undefined, task: Task) {
  return (
    !!previous &&
    !!task.content_id &&
    previous.content_id === task.content_id &&
    previous.kind === task.kind &&
    taskSource(previous) === taskSource(task) &&
    previous.context?.content_title === task.context?.content_title &&
    previous.context?.live_session_id === task.context?.live_session_id
  );
}

export function taskPlatform(kind: string) {
  const parts = kind.toLowerCase().split(/[.:/_-]/);
  const bili = parts.includes("bilibili") || parts.includes("b站");
  const douyin = parts.includes("douyin") || parts.includes("抖音");
  if (bili === douyin) return null;
  return bili ? "bilibili" : "douyin";
}

export const taskStateGroups = [
  {
    label: "等待与执行",
    states: ["PENDING", "QUEUED", "RUNNING", "RETRY_WAITING"],
  },
  {
    label: "等待外部条件",
    states: ["WAITING_DEPENDENCY", "WAITING_BUDGET", "WAITING_AUTH"],
  },
  {
    label: "已结束",
    states: ["SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"],
  },
] as const satisfies ReadonlyArray<{
  label: string;
  states: readonly Task["state"][];
}>;

export function taskProgressLabel(task: Pick<Task, "progress" | "state">) {
  if (task.progress !== null) return `${Math.round(task.progress * 100)}%`;
  return task.state === "RUNNING" ? "进度未知" : "暂无进度";
}

export function taskAttemptLabel(attemptNo: number) {
  return attemptNo === 0 ? "尚未开始" : `${attemptNo} 次尝试`;
}

export function taskStateDescription(task: Pick<Task, "state">) {
  switch (task.state) {
    case "PENDING":
      return "任务已创建，正在完成登记。";
    case "QUEUED":
      return "任务已进入队列，等待执行资源。";
    case "RUNNING":
      return "任务正在后台执行，离开此页面不会中断。";
    case "WAITING_DEPENDENCY":
      return "前置任务完成后将继续执行。";
    case "WAITING_BUDGET":
      return "预算可用后将继续执行，已登记的执行上下文会保留。";
    case "WAITING_AUTH":
      return "完成对应的平台授权验证后将继续执行。";
    case "RETRY_WAITING":
      return "本次尝试未完成，将在计划时间自动重试。";
    case "PARTIAL_SUCCESS":
      return "任务已经结束，但仍有缺失输入或未产出部分结果。";
    case "SUCCESS":
      return "任务已完成，结果版本与执行记录均已保留。";
    case "FAILED":
      return "任务未能完成，请结合执行记录和状态说明排查。";
    case "CANCELLED":
      return "任务已取消，已有执行记录仍可查看。";
  }
}

export function safeResultUrl(value: string | null) {
  if (!value) return null;
  try {
    const url = new URL(value, window.location.origin);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}
