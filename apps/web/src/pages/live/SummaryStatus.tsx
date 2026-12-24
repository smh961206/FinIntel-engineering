import { CircleAlert } from "lucide-react";

import type { ApiSchemas } from "../../api/client";
import { InlineLoading, Spinner } from "../../components/ui/skeleton";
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
  const marked = animated || failed;
  return (
    <div className="flex min-h-full px-4 py-6 sm:px-6">
      <div className="w-full max-w-xl">
        <div role={failed ? "alert" : "status"} className="flex items-start gap-2.5">
          {animated ? (
            <Spinner className="mt-1 size-4 text-accent" />
          ) : failed ? (
            <CircleAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
          ) : null}
          <div className="min-w-0 flex-1">
            <h3
              className={cn(
                "text-sm font-semibold leading-6",
                failed ? "text-warning" : "text-ink",
              )}
            >
              {titles[progress.summary_state]}
            </h3>
            <p className="mt-0.5 text-sm leading-6 text-secondary">{progress.summary_message}</p>
          </div>
        </div>
        <div
          className={cn(
            "mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1",
            marked && "pl-[1.625rem]",
          )}
        >
          <Button
            size="compact"
            variant="ghost"
            className="px-0 text-accent hover:bg-transparent hover:text-accent-hover hover:underline"
            onClick={open}
          >
            查看逐字稿
          </Button>
          {loading && openTimeline && (
            <Button
              size="compact"
              variant="ghost"
              className="px-0 hover:bg-transparent hover:text-ink hover:underline"
              onClick={openTimeline}
            >
              查看时间轴
            </Button>
          )}
          {progress.task_id && (
            <Button
              asChild
              size="compact"
              variant="ghost"
              className="px-0 hover:bg-transparent hover:text-ink hover:underline"
            >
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
