import type { ApiSchemas } from "../../api/client";
import { InlineLoading, Spinner } from "../../components/ui/skeleton";
import { Button } from "../../components/ui/button";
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
  sessionId,
  compact = false,
}: {
  progress: Progress;
  open: () => void;
  sessionId?: string;
  compact?: boolean;
}) {
  const failed = progress.summary_state === "FAILED";
  return (
    <div
      className={
        compact
          ? "flex flex-col items-center justify-center gap-3 border-t border-border px-4 py-5 text-center sm:px-6"
          : "flex min-h-full flex-col items-center justify-center gap-3 px-4 py-5 text-center"
      }
    >
      <div role={failed ? "alert" : "status"} className="space-y-2">
        <h3 className={failed ? "font-medium text-warning" : "font-medium text-ink"}>
          {(summaryInProgress(progress.summary_state) || progress.summary_state === "READY") && (
            <Spinner className="mr-2 inline-block align-text-bottom text-accent" />
          )}
          {titles[progress.summary_state]}
        </h3>
        <p className="max-w-sm text-sm text-muted">{progress.summary_message}</p>
      </div>
      <div className="flex flex-wrap justify-center gap-2">
        <Button size="compact" onClick={open}>
          查看逐字稿
        </Button>
        {progress.task_id && (
          <Button asChild size="compact" variant="secondary">
            <a
              href={
                sessionId ? liveTaskHref(progress.task_id, sessionId) : "/tasks/" + progress.task_id
              }
            >
              查看任务详情
            </a>
          </Button>
        )}
      </div>
    </div>
  );
}
