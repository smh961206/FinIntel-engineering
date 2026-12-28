import { TextAlignStart } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { ReadingPlaceholder } from "./ReadingPlaceholder";
import { sessionTasksHref } from "./sessionTasks";
import { summaryBadge, summaryBusy, summaryPublished, summaryTiming } from "./summaryState";

type Progress = ApiSchemas["LiveAnalysisProgress"];

// 只显示一次具体进展。第一句后的说明和操作建议另起一行。
function statusText(progress: Progress | null | undefined) {
  if (!progress) return { title: "暂无下播整场总结" };
  if (summaryPublished(progress))
    return { title: "暂未读到已发布的总结", description: "请稍后重新查看。" };
  const message = progress.summary_message.trim();
  if (!message) {
    const title =
      progress.summary_state === "NONE" ? "暂无下播整场总结" : summaryBadge(progress).label;
    return { title };
  }
  const split = message.search(/。|，(?=请)/);
  if (split < 0) return { title: message };
  const description = message.slice(split + 1).trim();
  return {
    title: message.slice(0, split),
    description: description === "请查看任务记录。" ? undefined : description,
  };
}

export function SummaryStatus({
  progress,
  openTimeline,
  sessionId,
}: {
  progress: Progress | null | undefined;
  openTimeline?: (() => void) | undefined;
  sessionId?: string;
}) {
  const state = progress?.summary_state;
  const busy = summaryBusy(progress);
  const badge = progress && summaryBadge(progress);
  const showTimeline = !progress || busy || state === "FAILED";
  const tone =
    state === "CANCELLED" || state === "UNAVAILABLE" || summaryPublished(progress)
      ? "warning"
      : badge?.tone;
  return (
    <ReadingPlaceholder
      icon={TextAlignStart}
      {...statusText(progress)}
      label={summaryPublished(progress) ? "待核对" : badge?.label}
      tone={tone}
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
