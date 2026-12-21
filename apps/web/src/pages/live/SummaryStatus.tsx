import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";

type Progress = ApiSchemas["LiveAnalysisProgress"];

const titles = {
  NONE: "暂无整场总结",
  WAITING: "等待生成整场总结",
  PROCESSING: "正在生成整场总结",
  FAILED: "整场总结生成失败",
  CANCELLED: "整场总结已取消",
  READY: "正在读取已发布的总结",
};

export function SummaryStatus({ progress, open }: { progress: Progress; open: () => void }) {
  const failed = progress.summary_state === "FAILED";
  return (
    <div className="flex min-h-full flex-col items-center justify-center gap-3 px-4 py-5 text-center">
      <div role={failed ? "alert" : "status"} className="space-y-2">
        <h3 className={failed ? "font-medium text-warning" : "font-medium text-ink"}>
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
            <a href={"/tasks/" + progress.task_id}>查看任务详情</a>
          </Button>
        )}
      </div>
    </div>
  );
}
