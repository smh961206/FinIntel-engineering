import { Ban, CircleAlert, Clock3, FileText, Sparkles, type LucideIcon } from "lucide-react";

import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { RefreshLine } from "../../components/ui/skeleton";
import { cn } from "../../lib/utils";
import { PlaceholderArt } from "./ReadingPlaceholder";
import { sessionTasksHref } from "./sessionTasks";

type Progress = ApiSchemas["LiveAnalysisProgress"];

const titles = {
  NONE: "暂无下播整场总结",
  WAITING: "等待生成下播整场总结",
  PROCESSING: "正在生成下播整场总结",
  PARTIAL: "下播整场总结已生成，但覆盖不完整",
  FAILED: "下播整场总结生成失败",
  CANCELLED: "下播整场总结已取消",
  READY: "正在读取已发布的下播整场总结",
  UNAVAILABLE: "暂无可总结的逐字稿",
};

const stateMeta: Record<
  Progress["summary_state"],
  { icon: LucideIcon; tone: string; animated: boolean }
> = {
  NONE: { icon: FileText, tone: "text-muted", animated: false },
  WAITING: { icon: Clock3, tone: "text-accent", animated: true },
  PROCESSING: { icon: Sparkles, tone: "text-accent", animated: true },
  PARTIAL: { icon: CircleAlert, tone: "text-warning", animated: false },
  FAILED: { icon: CircleAlert, tone: "text-warning", animated: false },
  CANCELLED: { icon: Ban, tone: "text-muted", animated: false },
  READY: { icon: FileText, tone: "text-accent", animated: true },
  UNAVAILABLE: { icon: FileText, tone: "text-muted", animated: false },
};

function summaryInProgress(state: Progress["summary_state"]) {
  return state === "WAITING" || state === "PROCESSING";
}

export function SummaryUpdate({ state }: { state: Progress["summary_state"] | undefined }) {
  if (!state || !summaryInProgress(state)) return null;
  return (
    <div role="status" className="relative overflow-hidden px-5 pt-4 text-sm text-secondary">
      <RefreshLine active />
      {state === "WAITING"
        ? "等待生成新版总结，当前显示上一版"
        : "正在生成新版总结，当前显示上一版"}
    </div>
  );
}

export function SummaryStatus({
  progress,
  openTimeline,
  sessionId,
}: {
  progress: Progress;
  openTimeline?: (() => void) | undefined;
  sessionId?: string;
}) {
  const meta = stateMeta[progress.summary_state];
  const Icon = meta.icon;
  const failed = progress.summary_state === "FAILED";
  const loading = summaryInProgress(progress.summary_state);
  const showTimeline = Boolean(openTimeline) && (loading || failed);
  return (
    <div className="flex min-h-full flex-col items-center justify-center px-4 py-6 text-center">
      <div role={failed ? "alert" : "status"} className="flex flex-col items-center">
        <div className="flex items-center justify-center gap-2">
          <Icon
            aria-hidden
            data-summary-icon
            className={cn(
              "size-4 shrink-0",
              meta.tone,
              meta.animated && "motion-safe:animate-pulse",
            )}
          />
          <h3
            className={cn("text-sm font-semibold leading-6", failed ? "text-warning" : "text-ink")}
          >
            {titles[progress.summary_state]}
          </h3>
        </div>
        <p className="mt-1 max-w-md text-sm leading-6 text-secondary">{progress.summary_message}</p>
        <PlaceholderArt icon={FileText} animated={meta.animated} />
      </div>
      {(showTimeline || progress.task_id) && (
        <div className="flex flex-wrap items-center justify-center gap-x-4 gap-y-1">
          {showTimeline && (
            <Button
              size="compact"
              variant="ghost"
              className="px-0 text-accent hover:bg-transparent hover:text-accent-hover hover:underline"
              onClick={openTimeline}
            >
              查看时间轴
            </Button>
          )}
          {progress.task_id && (
            <SummaryTaskLink progress={progress} sessionId={sessionId} muted={showTimeline} />
          )}
        </div>
      )}
    </div>
  );
}

function SummaryTaskLink({
  progress,
  sessionId,
  muted = false,
}: {
  progress: Progress;
  sessionId?: string | undefined;
  muted?: boolean;
}) {
  if (!progress.task_id) return null;
  return (
    <Button
      asChild
      size="compact"
      variant="ghost"
      className={cn(
        "px-0 hover:bg-transparent hover:underline",
        muted ? "text-secondary hover:text-ink" : "text-accent hover:text-accent-hover",
      )}
    >
      <a
        href={
          sessionId
            ? sessionTasksHref(sessionId, { kind: "live.summary" })
            : "/tasks?kind=live.summary"
        }
      >
        查看任务
      </a>
    </Button>
  );
}
