import { AudioLines, CircleAlert, FileText, ListTree } from "lucide-react";

import type { ApiSchemas } from "../../api/client";
import { InlineLoading, Skeleton, Spinner } from "../../components/ui/skeleton";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { liveTaskHref } from "../taskPresentation";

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

function summaryInProgress(state: Progress["summary_state"]) {
  return state === "WAITING" || state === "PROCESSING";
}

export function SummaryUpdate({ state }: { state: Progress["summary_state"] | undefined }) {
  if (!state || !summaryInProgress(state)) return null;
  return (
    <InlineLoading
      className="px-5 pt-4"
      label={
        state === "WAITING"
          ? "等待生成新版总结，当前显示上一版"
          : "正在生成新版总结，当前显示上一版"
      }
    />
  );
}

export function SummaryStatus({
  progress,
  open,
  openTimeline,
  sessionId,
}: {
  progress: Progress;
  open: () => void;
  openTimeline?: () => void;
  sessionId?: string;
}) {
  const failed = progress.summary_state === "FAILED";
  const loading = summaryInProgress(progress.summary_state);
  const animated = loading || progress.summary_state === "READY";
  const neutral =
    progress.summary_state === "CANCELLED" || progress.summary_state === "UNAVAILABLE";
  return (
    <div className="flex min-h-full items-start justify-center px-4 py-5 sm:px-6">
      <div className="w-full max-w-2xl overflow-hidden rounded-xl border border-border/80 bg-surface shadow-sm">
        <div
          role={failed ? "alert" : "status"}
          className="flex items-start gap-3.5 px-4 py-4 sm:px-5 sm:py-5"
        >
          <span
            aria-hidden
            className={cn(
              "grid size-10 shrink-0 place-items-center rounded-xl",
              failed
                ? "bg-warning/10 text-warning"
                : animated
                  ? "bg-accent-soft text-accent"
                  : neutral
                    ? "bg-surface-muted text-muted"
                    : "bg-accent-soft text-accent",
            )}
          >
            {animated ? (
              <Spinner className="size-5" />
            ) : failed ? (
              <CircleAlert className="size-5" />
            ) : (
              <FileText className="size-5" strokeWidth={1.8} />
            )}
          </span>
          <div className="min-w-0 flex-1 space-y-1 text-left">
            <h3
              className={cn(
                "text-base font-semibold leading-6 tracking-tight",
                failed ? "text-warning" : "text-ink",
              )}
            >
              {titles[progress.summary_state]}
            </h3>
            <p className="text-sm leading-6 text-secondary">{progress.summary_message}</p>
          </div>
        </div>
        {loading && (
          <div
            aria-hidden
            data-testid="summary-loading-preview"
            className="space-y-2.5 border-t border-border/60 bg-surface-muted/30 px-4 py-4 sm:px-5"
          >
            <Skeleton className="h-2.5 w-24" />
            <Skeleton className="h-2.5 w-[92%]" />
            <Skeleton className="h-2.5 w-[68%]" />
          </div>
        )}
        <div className="flex flex-wrap gap-2 border-t border-border/70 bg-surface-muted/35 px-4 py-3 sm:px-5">
          {loading && openTimeline && (
            <Button size="compact" variant="secondary" onClick={openTimeline}>
              <ListTree aria-hidden />
              查看时间轴
            </Button>
          )}
          <Button size="compact" variant="primary" onClick={open}>
            <AudioLines aria-hidden />
            查看逐字稿
          </Button>
          {progress.task_id && (
            <Button asChild size="compact" variant="secondary" className="sm:ml-auto">
              <a
                href={
                  sessionId
                    ? liveTaskHref(progress.task_id, sessionId)
                    : "/tasks/" + progress.task_id
                }
              >
                查看任务详情
              </a>
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
