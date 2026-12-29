import { ReceiptText } from "lucide-react";
import { useState } from "react";
import type { ServiceUsage } from "../../api/externalServices";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { Button } from "../../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../../components/ui/dialog";
import { formatBeijingTime, formatMoney } from "../../lib/utils";
import { formatUsage } from "../../lib/usage";
import { isBillingId } from "../billingNavigation";
import { costSourceLabels } from "../taskBill";
import { taskTitle } from "../taskPresentation";
import { cacheUsage, usagePurposes } from "./billUsage";

export function BillEvidence({ item }: { item: ServiceUsage }) {
  const [blocked, setBlocked] = useState<string | null>(null);
  const task = isBillingId(item.task_id);
  const settled = item.state === "settled";
  const identifier = (label: string, value: string) => (
    <div className="flex flex-wrap items-center gap-x-1">
      <span className="min-w-0 font-mono text-xs wrap-anywhere">{value}</span>
      <CopyValue compact label={label} value={value} onBlocked={setBlocked} />
    </div>
  );
  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button
          variant="ghost"
          size="compact"
          className="mt-0.5 h-auto min-h-8 px-1 text-xs text-accent pointer-coarse:min-h-11"
          aria-label={"计价明细 · 预留 #" + item.reservation_id.slice(0, 8)}
        >
          计价明细
        </Button>
      </DialogTrigger>
      <DialogContent
        motion="right-sheet"
        className="w-full max-w-[calc(100vw-16px)] sm:w-[min(38rem,100vw)]"
      >
        <DialogHeader>
          <DialogTitle icon={ReceiptText}>计价明细</DialogTitle>
          <DialogDescription>
            按原预留合并入账流水，使用调用当时的记录。合并费用不拆算到单次请求。
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          <dl className="grid grid-cols-[5rem_minmax(0,1fr)] items-baseline gap-x-3 gap-y-2 text-sm leading-6 [&_dd]:wrap-anywhere [&_dt]:text-secondary">
            <dt>服务模型</dt>
            <dd>
              {item.provider} · {item.model_id}
            </dd>
            <dt>调用登记</dt>
            <dd>{formatBeijingTime(item.created_at, "exact")}（北京时间）</dd>
            <dt>来源</dt>
            <dd>
              {task
                ? [item.creator_name, item.content_title].filter(Boolean).join(" · ") ||
                  "内容来源未确认"
                : "没有可核实的关联任务"}
            </dd>
            {task && item.task_kind && (
              <>
                <dt>任务类型</dt>
                <dd>
                  {taskTitle(item.task_kind, item.task_stage)}
                  {item.attempt_no && " · 第 " + String(item.attempt_no) + " 次尝试"}
                </dd>
              </>
            )}
            {task && item.live_started_at && (
              <>
                <dt>开播时间</dt>
                <dd>{formatBeijingTime(item.live_started_at, "exact")}</dd>
              </>
            )}
            {task && isBillingId(item.live_session_id) && (
              <>
                <dt>场次编号</dt>
                <dd>{identifier("场次编号", item.live_session_id)}</dd>
              </>
            )}
            {isBillingId(item.task_id) && (
              <>
                <dt>任务编号</dt>
                <dd>{identifier("任务编号", item.task_id)}</dd>
              </>
            )}
            <dt>预留编号</dt>
            <dd>{identifier("预留编号", item.reservation_id)}</dd>
            <dt>用途</dt>
            <dd>{item.purpose ? usagePurposes[item.purpose] : "未记录"}</dd>
            <dt>运行配置</dt>
            <dd>{item.runtime_revision ? "V" + String(item.runtime_revision) : "未记录"}</dd>
            <dt>价格版本</dt>
            <dd>{item.price_versions?.join("、") || "未记录"}</dd>
            <dt>已知用量</dt>
            <dd>
              {formatUsage(item.tokens, item.audio_seconds, "exact")}
              {(item.cache_hit_tokens != null || item.cache_miss_tokens != null) && (
                <p className="text-xs text-secondary">
                  {cacheUsage(item.cache_hit_tokens, item.cache_miss_tokens)}
                </p>
              )}
            </dd>
            {settled && item.settled_at && (
              <>
                <dt>最后入账</dt>
                <dd>{formatBeijingTime(item.settled_at, "exact")}</dd>
              </>
            )}
            <dt>已结算</dt>
            <dd className="font-medium tabular-nums">
              {settled && item.actual_amount !== null
                ? formatMoney(item.actual_amount, item.currency, "exact")
                : item.state === "unknown"
                  ? "金额待对账"
                  : "未取得已结算金额"}
            </dd>
            {settled &&
              item.cost_sources?.map(({ source, amount }) => (
                <div
                  key={source}
                  className="col-span-2 flex flex-wrap justify-between gap-2 text-xs"
                >
                  <dt>{costSourceLabels[source]}</dt>
                  <dd>{formatMoney(amount, item.currency, "exact")}</dd>
                </div>
              ))}
            <dt>实际扣款</dt>
            <dd>未取得扣款凭证，请以供应商账单为准。</dd>
          </dl>
          <ManualCopy text={blocked} close={() => setBlocked(null)} />
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
