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
  return (
    <div className="flex min-h-full flex-col items-center justify-center gap-3 px-4 py-5 text-center">
      <div role={failed ? "alert" : "status"} className="space-y-2">
        {loading && <Spinner className="mx-auto size-6 text-accent" />}
        <h3 className={failed ? "font-medium text-warning" : "font-medium text-ink"}>
          {progress.summary_state === "READY" && (
            <Spinner className="mr-2 inline-block align-text-bottom text-accent" />
          )}
          {titles[progress.summary_state]}
        </h3>
        {loading && (
          <p className="max-w-sm text-sm text-secondary">
            正式总结需要一些时间，可以先查看已发布的实时主题时间轴，或阅读已生成的逐字稿。
          </p>
        )}
        <p className="max-w-sm text-sm text-muted">{progress.summary_message}</p>
      </div>
      <div className="flex flex-wrap justify-center gap-2">
        {loading && openTimeline && (
          <Button size="compact" onClick={openTimeline}>
            查看时间轴
          </Button>
        )}
        <Button
          size="compact"
          variant={loading && openTimeline ? "secondary" : "primary"}
          onClick={open}
        >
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
