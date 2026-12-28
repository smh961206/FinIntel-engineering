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
  attention: "未归档且未恢复的失败、等待授权或预算、需核对的任务。已补交待核和普通自动重试不计入",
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
    <section aria-label="任务状态统计" className="border-b border-border px-2 py-1.5 @sm:px-4">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-1.5 @[36rem]:grid-cols-[repeat(4,minmax(0,1fr))_auto]">
        <Button
          variant="ghost"
          size="compact"
          aria-expanded={expanded}
          className="order-2 h-auto min-h-9 px-2 text-secondary pointer-coarse:min-h-11"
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
              "h-auto min-h-9 min-w-0 flex-wrap justify-between gap-1 px-2 py-1 @[36rem]:justify-center @[36rem]:gap-x-2 text-secondary pointer-coarse:min-h-11 @[48rem]:px-3",
              key !== (focus ?? "attention") &&
                (expanded
                  ? "@max-[36rem]:order-3 @max-[36rem]:col-span-full"
                  : "@max-[36rem]:hidden"),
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
      {expanded && summary.recovered !== undefined && (
        <dl
          aria-label="历史任务核验"
          className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs leading-5 text-secondary"
        >
          {(
            [
              ["unresolved", "未恢复失败"],
              ["reconciling", summary.billing_pending === undefined ? "待对账" : "待核总数"],
              ["billing_pending", "费用待核"],
              ["delivery_pending", "交付待核"],
              ["delivered_pending", "已补交待核"],
              ["other_pending", "其他待核"],
              ["recovered", "已恢复"],
              ["replaced", "已替代"],
              ["cancelled", "已取消"],
              ["archived", "已归档"],
            ] as const
          ).map(
            ([key, label]) =>
              summary[key] !== undefined && (
                <div key={key} className="flex gap-1">
                  <dt>{label}</dt>
                  <dd className="font-medium tabular-nums">
                    {summary[key].toLocaleString("zh-CN")}
                  </dd>
                </div>
              ),
          )}
        </dl>
      )}
      {expanded && (
        <p className="mt-2 text-xs leading-5 text-muted">
          全范围统计，各项可重叠。
          {summary.recovered !== undefined && "搜索核验状态名称可查看明细。"}
          {!!summary.delivered_pending && "已补交待核仅保留原响应记录，不计入需要处理。"}
          {focus ? "再点取消。" : "点击筛选。"}
          {focus && <span className="block">{meaning[focus]}</span>}
        </p>
      )}
    </section>
  );
}
