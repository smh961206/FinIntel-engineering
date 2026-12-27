import { type ApiSchemas } from "../api/client";
import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import { taskFocusLabels, type TaskFocus } from "./taskFilters";

const keys = Object.keys(taskFocusLabels) as TaskFocus[];
const meaning = {
  active: "所有未结束任务",
  waiting: "等待上游、预算、授权或重试",
  attention: "未恢复的失败、等待授权或预算、外部结果待对账。普通自动重试不计入",
  partial: "部分完成的任务",
  completed_today: "北京时间今天更新为成功的任务",
} satisfies Record<TaskFocus, string>;

type Summary = ApiSchemas["TaskSummary"];
export function TaskSummaryBar({
  summary,
  focus,
  onChange,
}: {
  summary: Summary;
  focus: TaskFocus | undefined;
  onChange: (key: TaskFocus) => void;
}) {
  return (
    <section aria-label="任务状态统计" className="border-b border-border px-4 py-3">
      <div className="grid grid-cols-2 gap-1.5 @[32rem]:grid-cols-5">
        {keys.map((key) => (
          <Button
            key={key}
            variant="ghost"
            size="compact"
            aria-pressed={key === focus}
            title={meaning[key]}
            onClick={() => onChange(key)}
            className={cn(
              "h-auto min-h-10 min-w-0 flex-wrap justify-between gap-1 border-border px-2 py-1.5 text-secondary last:col-span-2 pointer-coarse:min-h-11 @[32rem]:last:col-span-1 @[48rem]:px-3",
              key === focus && "border-accent/40 bg-accent-soft text-accent hover:bg-accent-soft",
            )}
          >
            <span>{taskFocusLabels[key]}</span>
            <span
              className={cn(
                "min-w-0 text-sm font-semibold break-all text-ink tabular-nums",
                key === "attention" && summary[key] > 0 && "text-danger",
                key === focus && "text-accent",
              )}
            >
              {summary[key].toLocaleString("zh-CN")}
            </span>
          </Button>
        ))}
      </div>
      <p className="mt-2 text-xs leading-5 text-muted">
        按全部匹配任务统计，各项可重叠。{focus ? "再次点击取消筛选。" : "点击数字筛选。"}
        {focus && meaning[focus]}
      </p>
    </section>
  );
}
