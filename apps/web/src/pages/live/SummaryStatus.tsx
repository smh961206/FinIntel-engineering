import { ArrowRight, CircleAlert, FileText, type LucideIcon } from "lucide-react";

import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { RefreshLine, Spinner } from "../../components/ui/skeleton";
import { summaryBadge, summaryBusy, summaryTiming } from "./summaryState";
import { StatusBadge } from "../../components/ui/badge";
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
  { icon?: LucideIcon; tone: string; loading: boolean }
> = {
  NONE: { icon: FileText, tone: "text-muted", loading: false },
  WAITING: { tone: "text-accent", loading: true },
  PROCESSING: { tone: "text-accent", loading: true },
  PARTIAL: { icon: CircleAlert, tone: "text-warning", loading: false },
  FAILED: { icon: CircleAlert, tone: "text-warning", loading: false },
  CANCELLED: { icon: CircleAlert, tone: "text-warning", loading: false },
  READY: { tone: "text-accent", loading: true },
  UNAVAILABLE: { icon: CircleAlert, tone: "text-warning", loading: false },
};

export function SummaryUpdate({
  state,
  progress,
}: {
  state: Progress["summary_state"] | undefined;
  progress?: Progress | null | undefined;
}) {
  if (!state || state === "NONE" || state === "READY") return null;
  const badge = progress ? summaryBadge(progress) : null;
  return (
    <div role="status" className="relative overflow-hidden px-5 pt-4 text-sm text-secondary">
      <RefreshLine active={state === "PROCESSING"} />
      {badge && <StatusBadge tone={badge.tone}>{badge.label}</StatusBadge>}
      <span className="ml-2">{progress?.summary_message}</span>
      {progress && summaryTiming(progress) && <p>{summaryTiming(progress)}</p>}
      {(state === "WAITING" || state === "PROCESSING") && (
        <p>
          {state === "WAITING"
            ? "等待生成新版总结，当前显示上一版"
            : "正在生成新版总结，当前显示上一版"}
        </p>
      )}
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
  const warning = meta.tone === "text-warning";
  const loading = summaryBusy(progress);
  const badge = summaryBadge(progress);
  const showArtwork =
    progress.summary_state === "WAITING" || progress.summary_state === "PROCESSING";
  const showTimeline = Boolean(openTimeline) && (loading || failed);
  const showTasks = !!progress.task_id || !!(sessionId && progress.summary_wait_reason);
  const showActions = showTimeline || showTasks;
  return (
    <div className="flex min-h-full flex-col items-center justify-center px-4 py-6 text-center">
      <div role={failed ? "alert" : "status"} className="flex flex-col items-center">
        {showArtwork && (
          <PlaceholderArt icon={FileText} animated={progress.summary_state === "PROCESSING"} />
        )}
        <StatusBadge tone={badge.tone}>{badge.label}</StatusBadge>
        <div className="mt-2 flex items-center justify-center gap-2">
          {meta.loading && !showArtwork ? (
            <Spinner className={cn("size-4", meta.tone)} />
          ) : Icon ? (
            <Icon
              aria-hidden
              data-summary-state-icon
              className={cn("size-4 shrink-0", meta.tone)}
            />
          ) : null}
          <h3
            className={cn("text-sm font-semibold leading-6", warning ? "text-warning" : "text-ink")}
          >
            {titles[progress.summary_state]}
          </h3>
        </div>
        <p className="mt-1 max-w-md text-sm leading-6 text-secondary">{progress.summary_message}</p>
        {summaryTiming(progress) && (
          <p className="mt-1 text-xs text-muted">{summaryTiming(progress)}</p>
        )}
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
      <a
        href={
          sessionId
            ? sessionTasksHref(sessionId, allTasks ? {} : { kind: "live.summary" })
            : "/tasks?kind=live.summary"
        }
      >
        查看任务
      </a>
    </Button>
  );
}
