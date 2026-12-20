import type { Task } from "../api/tasks";

export const controlLabels = {
  none: "—",
  pause_requested: "暂停中",
  paused: "已暂停",
  cancel_requested: "取消中",
} satisfies Record<Task["control"], string>;

const taskKinds: Record<string, { title: string; description: string; output: string }> = {
  "runtime.fake": {
    title: "运行时模拟任务",
    description: "验证后台队列、进度更新及失败重试。",
    output: "模拟执行记录",
  },
  "ai.fake": {
    title: "AI 模拟任务",
    description: "验证模拟 AI 请求、结果生成和费用结算。",
    output: "模拟 AI 回答",
  },
  "live_segment.asr": {
    title: "直播音频转写",
    description: "将录制音频转换为带时间定位的原始逐字稿。",
    output: "原始逐字稿",
  },
  "live_segment.correct": {
    title: "直播逐字稿校对",
    description: "根据原始转写和上下文校对财经术语与识别错误。",
    output: "校对后逐字稿",
  },
  "live_segment.classify_entities": {
    title: "财经实体识别",
    description: "检查校对后的逐字稿并识别相关财经实体。",
    output: "实体关联记录",
  },
  "transcript.reading_layout": {
    title: "逐字稿语义分段",
    description: "根据逐字稿上下文整理完整句子和阅读段落。",
    output: "逐字稿阅读分段",
  },
  "timeline.delta": {
    title: "直播主题时间轴更新",
    description: "根据逐字稿更新直播主题及对应的证据区间。",
    output: "主题时间轴版本",
  },
  "live.partial_report": {
    title: "直播阶段报告生成",
    description: "基于已有覆盖范围与逐字稿生成可引用的阶段报告。",
    output: "直播阶段报告",
  },
  "live.partial_report.index": {
    title: "直播报告索引",
    description: "为已生成的直播报告登记可检索的索引。",
    output: "报告索引",
  },
};

export function taskTitle(kind: string) {
  return taskKinds[kind]?.title ?? kind;
}

export function taskDescription(kind: string) {
  return taskKinds[kind]?.description ?? "该任务尚无业务说明，可通过类型、关联内容和执行记录识别。";
}

export function taskOutputLabel(kind: string) {
  return taskKinds[kind]?.output ?? "任务结果";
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
