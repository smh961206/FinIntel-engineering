import { useState } from "react";
import { ChevronDown } from "lucide-react";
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
  const [expanded, setExpanded] = useState(false);
  return (
    <section aria-label="任务状态统计" className="border-b border-border px-4 py-3">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-1.5 @[32rem]:grid-cols-5">
        <Button
          variant="ghost"
          size="compact"
          aria-expanded={expanded}
          className="order-2 h-auto min-h-10 px-2 text-muted pointer-coarse:min-h-11 @[32rem]:hidden"
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? "收起统计" : "全部统计"}
          <ChevronDown aria-hidden className={cn(expanded && "rotate-180")} />
        </Button>
        {keys.map((key) => (
          <Button
            key={key}
            variant="ghost"
            size="compact"
            aria-pressed={key === focus}
            title={meaning[key]}
            onClick={() => onChange(key)}
            className={cn(
              "h-auto min-h-10 min-w-0 flex-wrap justify-between gap-1 border-border px-2 py-1.5 text-secondary pointer-coarse:min-h-11 @[48rem]:px-3",
              key !== (focus ?? "attention") &&
                (expanded
                  ? "@max-[32rem]:order-3 @max-[32rem]:col-span-full"
                  : "@max-[32rem]:hidden"),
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
        全范围统计，各项可重叠。{focus ? "再点取消。" : "点击筛选。"}
        {focus && <span className="block">{meaning[focus]}</span>}
      </p>
    </section>
  );
}
