import type { ApiSchemas } from "../../api/client";
import type { ReadingStatus } from "./readingStatus";
import { ReadingPlaceholder } from "./ReadingPlaceholder";
import { sessionTasksHref } from "./sessionTasks";
import {
  summaryBadge,
  summaryBusy,
  summaryHasNoTranscript,
  summaryPublished,
  summaryTiming,
} from "./summaryState";

type Progress = ApiSchemas["LiveAnalysisProgress"];

// 收尾阶段的完整说明保留在页签提示和处理进度中。需要人工核对的原因沿用服务端原文。
const waitingTitles: Partial<Record<NonNullable<Progress["summary_wait_reason"]>, string>> = {
  LIVE: "等待下播",
  ARCHIVE: "等待录像封存",
  AUDIO: "等待音频核验",
  TEXT: "等待逐字稿完成",
  DISPATCH: "等待调度",
  QUEUE: "排队中",
  RECOVERY: "等待任务恢复",
};

function statusText(progress: Progress | null | undefined) {
  if (!progress) return { title: "暂无下播整场总结" };
  if (summaryHasNoTranscript(progress))
    return { title: "未生成整场总结", description: "未形成可用逐字稿，请查看转写任务和录制诊断。" };
  if (summaryPublished(progress))
    return { title: "暂未读到已发布的总结", description: "请稍后重新查看。" };
  const message = progress.summary_message.trim();
  const reason = progress.summary_wait_reason;
  const compact =
    progress.summary_state === "WAITING" && reason ? waitingTitles[reason] : undefined;
  if (!message) {
    if (compact) return { title: compact };
    if (progress.summary_state === "FAILED") return { title: "总结生成失败" };
    const title =
      progress.summary_state === "NONE" ? "暂无下播整场总结" : summaryBadge(progress).label;
    return { title };
  }
  const split = message.search(/。|，(?=请)/);
  const first = split < 0 ? message : message.slice(0, split);
  const description = split < 0 ? "" : message.slice(split + 1).trim();

  const title =
    progress.summary_state === "WAITING" && reason === "CONTINUE"
      ? first.replace(/^.*已保存，(?:正在)?等待/, "等待")
      : (compact ?? first);
  return {
    title: progress.summary_state === "FAILED" && title === "总结处理失败" ? "总结生成失败" : title,
    description: !description || description === "请查看任务记录。" ? undefined : description,
  };
}

export function SummaryStatus({
  progress,
  tab,
  openTimeline,
  sessionId,
}: {
  progress: Progress | null | undefined;
  tab?: ReadingStatus;
  openTimeline?: (() => void) | undefined;
  sessionId?: string;
}) {
  const state = progress?.summary_state;
  const busy = summaryBusy(progress);
  const badge = progress && summaryBadge(progress);
  const published = summaryPublished(progress);
  // 任务异常可能比汇总进度先到。此时正文与页签使用同一条任务，避免一边失败一边仍在生成。
  if (
    tab?.taskState &&
    tab.kind &&
    !(state === "FAILED" && tab.taskState === "FAILED") &&
    !(
      state === "WAITING" &&
      progress?.summary_wait_reason === "RECONCILE" &&
      tab.taskState === "RECONCILING"
    )
  )
    return (
      <ReadingPlaceholder
        panel="总结"
        status={tab}
        title={tab.detail}
        openTimeline={openTimeline}
        taskHref={sessionId ? sessionTasksHref(sessionId, { kind: tab.kind }) : undefined}
      />
    );
  const showTimeline = !progress || busy || state === "FAILED";
  const status: Pick<ReadingStatus, "label" | "tone" | "spinning" | "waiting"> = {
    label: published ? "待核对" : (badge?.label ?? "暂无"),
    tone: published || state === "CANCELLED" ? "warning" : (badge?.tone ?? "neutral"),
    spinning: state === "PROCESSING",
    waiting: !!badge?.waiting,
  };
  return (
    <ReadingPlaceholder
      panel="总结"
      status={status}
      {...statusText(progress)}
      timing={progress ? summaryTiming(progress, "compact") : undefined}
      openTimeline={showTimeline ? openTimeline : undefined}
      taskHref={progress ? taskHref(sessionId, progress) : undefined}
    />
  );
}

function taskHref(sessionId: string | undefined, progress: Progress) {
  const reason = progress.summary_wait_reason;
  if (!progress.task_id && !(sessionId && reason)) return;
  if (!sessionId) return "/tasks?kind=live.summary";
  const allTasks = reason && ["AUDIO", "TEXT", "RECOVERY", "ARCHIVE", "DISPATCH"].includes(reason);
  return sessionTasksHref(sessionId, allTasks ? {} : { kind: "live.summary" });
}
