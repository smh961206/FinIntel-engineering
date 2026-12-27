import { CheckCircle2, ChevronDown, CircleAlert } from "lucide-react";
import { useId, useState } from "react";

import type { ApiSchemas } from "../api/client";
import { StatusBadge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { formatMoney } from "../lib/utils";

type Review = NonNullable<NonNullable<ApiSchemas["Task"]["context"]>["review_detail"]>;
type ReviewSide = Review["baseline"];

function elapsed(value: number) {
  if (value < 1000) return `${value} 毫秒`;
  return `${Number((value / 1000).toFixed(2))} 秒`;
}

function SideCard({
  id,
  label,
  side,
  expanded,
  onToggle,
}: {
  id: string;
  label: string;
  side: ReviewSide;
  expanded: boolean;
  onToggle: () => void;
}) {
  const usage =
    side.input_tokens !== null || side.output_tokens !== null
      ? `用量 输入 ${side.input_tokens ?? "—"} / 输出 ${side.output_tokens ?? "—"} Token`
      : side.cost_cny != null || side.cost_unknown
        ? "用量 —"
        : null;
  const cost = side.cost_unknown
    ? "费用待对账"
    : side.cost_cny !== null
      ? `费用 ${formatMoney(side.cost_cny, "CNY")}`
      : null;
  const meta = [elapsed(side.elapsed_ms), usage, cost].filter(Boolean).join(" · ");
  return (
    <section
      aria-label={label}
      className="min-w-0 rounded-control border border-border bg-surface-muted/25 p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium text-ink">{label}</span>
        <StatusBadge tone={side.valid ? "success" : "danger"}>
          {side.valid ? "校验通过" : "校验失败"}
        </StatusBadge>
      </div>
      <p className="mt-1.5 truncate text-xs font-medium text-secondary" title={side.model}>
        {side.model}
      </p>
      <p className="mt-1 break-words text-xs leading-5 tabular-nums text-muted">{meta}</p>
      {!side.valid && side.reason && (
        <p className="mt-2 break-words text-xs leading-5 text-danger">{side.reason}</p>
      )}
      {side.output !== null && (
        <div className="mt-2 border-t border-border pt-2">
          <Button
            type="button"
            variant="ghost"
            size="compact"
            className="px-1 text-accent"
            aria-expanded={expanded}
            aria-controls={id}
            aria-label={`${expanded ? "收起" : "查看"}${label} 输出`}
            onClick={onToggle}
          >
            {expanded ? "收起输出" : "查看输出"}
            <ChevronDown
              aria-hidden
              className={expanded ? "rotate-180 transition-transform" : "transition-transform"}
            />
          </Button>
          {expanded && (
            <pre
              id={id}
              className="app-scrollbar mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-control bg-surface p-2 font-mono text-[11px] leading-5 text-secondary"
            >
              {JSON.stringify(side.output, null, 2)}
            </pre>
          )}
        </div>
      )}
    </section>
  );
}

export function TaskReviewResult({ review, completed }: { review: Review; completed: boolean }) {
  const id = useId();
  const [expanded, setExpanded] = useState({ baseline: false, candidate: false });
  const failed = [!review.baseline.valid && "基线 A", !review.candidate.valid && "候选 B"].filter(
    Boolean,
  );
  const samples = review.sample_version_ids.length;
  const passed = completed && review.safe_to_review && !failed.length && samples > 0;
  const conclusion = failed.length
    ? "A/B 评测未通过"
    : passed
      ? "A/B 评测通过"
      : "A/B 评测需要复核";
  const explanation = failed.length
    ? `${failed.join("、")} 未通过校验，请核对失败原因或评测记录。`
    : passed
      ? "基线 A 与候选 B 均通过结构与语义校验。"
      : !samples
        ? "缺少复核样本，无法确认评测通过。"
        : "评测结果仍需核验，请核对任务状态及费用。";
  const context = [
    review.mode === "provider" ? "真实模型" : "离线回放",
    samples > 0 && `${samples} 个历史样本`,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="@container/review-result space-y-3">
      <div className="flex items-start gap-2.5">
        {passed ? (
          <CheckCircle2 aria-hidden className="mt-0.5 size-4 shrink-0 text-success" />
        ) : (
          <CircleAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-danger" />
        )}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
            <p className="font-medium text-ink">{conclusion}</p>
            <span className="text-xs text-muted">{context}</span>
          </div>
          <p className="mt-0.5 break-words text-xs leading-5 text-secondary">{explanation}</p>
        </div>
      </div>
      <div className="grid gap-2 @xl/review-result:grid-cols-2">
        <SideCard
          id={`${id}-baseline`}
          label="基线 A"
          side={review.baseline}
          expanded={expanded.baseline}
          onToggle={() => setExpanded((open) => ({ ...open, baseline: !open.baseline }))}
        />
        <SideCard
          id={`${id}-candidate`}
          label="候选 B"
          side={review.candidate}
          expanded={expanded.candidate}
          onToggle={() => setExpanded((open) => ({ ...open, candidate: !open.candidate }))}
        />
      </div>
    </div>
  );
}
