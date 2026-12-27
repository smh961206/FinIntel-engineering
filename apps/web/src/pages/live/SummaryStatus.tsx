import { ArrowRight, CircleAlert, FileText, type LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";

import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { summaryBadge, summaryBusy, summaryPublished, summaryTiming } from "./summaryState";
import { StatusBadge } from "../../components/ui/badge";
import { cn } from "../../lib/utils";
import { PlaceholderArt } from "./ReadingPlaceholder";
import { sessionTasksHref } from "./sessionTasks";

type Progress = ApiSchemas["LiveAnalysisProgress"];

const titles = {
  NONE: "暂无下播整场总结",
  WAITING: "下播整场总结",
  PROCESSING: "下播整场总结",
  PARTIAL: "暂未读到已发布的下播整场总结",
  FAILED: "下播整场总结生成失败",
  CANCELLED: "下播整场总结已取消",
  READY: "暂未读到已发布的下播整场总结",
  UNAVAILABLE: "暂无可总结的逐字稿",
};

const stateIcons: Partial<Record<Progress["summary_state"], LucideIcon>> = {
  NONE: FileText,
  PARTIAL: CircleAlert,
  READY: CircleAlert,
  FAILED: CircleAlert,
  CANCELLED: CircleAlert,
  UNAVAILABLE: CircleAlert,
};

export function SummaryStatus({
  progress,
  openTimeline,
  sessionId,
}: {
  progress: Progress;
  openTimeline?: (() => void) | undefined;
  sessionId?: string;
}) {
  const Icon = stateIcons[progress.summary_state];
  const failed = progress.summary_state === "FAILED";
  const warning = Icon === CircleAlert;
  const loading = summaryBusy(progress);
  // 实际加载态由工作台渲染。到这里时本次读取已结束，仍没有正文。
  const missing = summaryPublished(progress);
  const badge = missing ? { label: "待核对", tone: "warning" as const } : summaryBadge(progress);
  const timing = summaryTiming(progress);
  const showTimeline = Boolean(openTimeline) && (loading || failed);
  const showTasks = !!progress.task_id || !!(sessionId && progress.summary_wait_reason);
  const showActions = showTimeline || showTasks;
  return (
    <div className="flex min-h-full flex-col items-center justify-center px-4 py-6 text-center">
      <div role={failed ? "alert" : "status"} className="flex max-w-full flex-col items-center">
        {loading && (
          <PlaceholderArt icon={FileText} animated={progress.summary_state === "PROCESSING"} />
        )}
        <div className="flex flex-wrap items-center justify-center gap-2">
          {Icon && (
            <Icon
              aria-hidden
              data-summary-state-icon
              className={cn("size-4 shrink-0", warning ? "text-warning" : "text-muted")}
            />
          )}
          <h3
            className={cn("text-sm font-semibold leading-6", warning ? "text-warning" : "text-ink")}
          >
            {titles[progress.summary_state]}
          </h3>
          <StatusBadge tone={badge.tone}>{badge.label}</StatusBadge>
        </div>
        <div
          className={cn("mt-2 max-w-md text-sm leading-6 text-secondary", loading && "min-h-12")}
        >
          <p>{missing ? "请稍后重新查看，或核对本场任务记录。" : progress.summary_message}</p>
          {timing && <p className="mt-1 text-xs tabular-nums text-muted">{timing}</p>}
        </div>
      </div>
      {showActions && (
        <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
          {showTimeline && (
            <Button size="compact" variant="primary" onClick={openTimeline}>
              查看时间轴 <ArrowRight aria-hidden />
            </Button>
          )}
          {showTasks && (
            <SummaryTaskLink
              progress={progress}
              sessionId={sessionId}
              variant={showTimeline ? "secondary" : "primary"}
            />
          )}
        </div>
      )}
    </div>
  );
}

function SummaryTaskLink({
  progress,
  sessionId,
  variant,
}: {
  progress: Progress;
  sessionId?: string | undefined;
  variant: "primary" | "secondary";
}) {
  const allTasks =
    progress.summary_wait_reason &&
    ["AUDIO", "TEXT", "RECOVERY", "ARCHIVE", "DISPATCH"].includes(progress.summary_wait_reason);
  return (
    <Button asChild size="compact" variant={variant}>
      <Link
        to={
          sessionId
            ? sessionTasksHref(sessionId, allTasks ? {} : { kind: "live.summary" })
            : "/tasks?kind=live.summary"
        }
      >
        查看任务
      </Link>
    </Button>
  );
}
