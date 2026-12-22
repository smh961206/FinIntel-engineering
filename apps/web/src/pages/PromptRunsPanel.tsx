import { EmptyState } from "../components/states";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ListChecks, RefreshCw } from "lucide-react";
import { useId, useState } from "react";
import { Link } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import { listPromptRuns, type PromptTemplate } from "../api/prompts";
import { Pagination } from "../components/Pagination";
import { PanelHeading } from "../components/PanelHeader";
import { ReadFailure } from "../components/ReadFailure";
import { Badge, StatusBadge, type StatusTone } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { InlineLoading } from "../components/ui/skeleton";
import { usePagination } from "../lib/usePagination";
import { cn, formatBeijingTime } from "../lib/utils";
import { taskTitle } from "./taskPresentation";

const statuses: Record<string, [string, StatusTone]> = {
  RUNNING: ["执行中", "accent"],
  VALIDATED: ["校验通过", "success"],
  PARTIAL: ["部分完成", "warning"],
  WAITING_BUDGET: ["等待预算", "warning"],
  WAITING_AUTH: ["等待授权", "warning"],
  RETRYABLE_FAILURE: ["可重试失败", "warning"],
  UNKNOWN_EXTERNAL: ["外部结果未知", "warning"],
  FAILED: ["执行失败", "danger"],
  CANCELLED: ["已取消", "neutral"],
};

function runSubject(run: ApiSchemas["PromptRun"]) {
  return [run.content_title, run.creator_name].filter(Boolean).join(" · ");
}

function RunTask({ run }: { run: ApiSchemas["PromptRun"] }) {
  if (!run.task_id) return <span className="text-secondary">未关联任务</span>;
  const title = run.task_kind ? taskTitle(run.task_kind) : "任务";
  const subject = runSubject(run);
  return (
    <div className="min-w-0 space-y-0.5">
      <p className="truncate font-medium text-ink" title={title}>
        {title}
      </p>
      <p className="truncate text-xs text-secondary" title={subject || "未关联内容"}>
        {subject || "未关联内容"}
      </p>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs">
        <span className="font-mono tabular-nums text-muted" title={run.task_id}>
          #{run.task_id.slice(0, 8)}
        </span>
        <Link
          className="text-accent hover:underline"
          to={"/tasks/" + run.task_id}
          onClick={(event) => event.stopPropagation()}
        >
          查看任务
        </Link>
      </div>
    </div>
  );
}

function RunRow({ run, templateKey }: { run: ApiSchemas["PromptRun"]; templateKey: string }) {
  const [expanded, setExpanded] = useState(false);
  const detailId = useId();
  const [label, tone] = statuses[run.state] ?? [run.state, "neutral"];
  const timestamp = formatBeijingTime(run.created_at);
  return (
    <tbody className="block rounded-lg border border-border @2xl:table-row-group @2xl:border-0">
      <tr
        className={cn(
          "grid cursor-pointer grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 rounded-lg p-3 interactive-row @2xl:table-row @2xl:border-b @2xl:border-border @2xl:[&>td]:px-2 @2xl:[&>td]:py-2",
          expanded && "bg-surface-muted/60",
        )}
        onClick={() => setExpanded(!expanded)}
      >
        <td>
          <Badge>V{run.revision}</Badge>
        </td>
        <td>
          <StatusBadge tone={tone}>{label}</StatusBadge>
        </td>
        <td className="col-span-full min-w-0 @2xl:col-span-1">
          <RunTask run={run} />
        </td>
        <td className="col-span-full min-w-0 text-sm wrap-anywhere">
          {run.task_code !== templateKey && (
            <span className="mr-1 font-medium text-accent">{run.task_code}</span>
          )}
          {run.model}
        </td>
        <td className="col-span-2 text-xs text-secondary tabular-nums">
          <time dateTime={run.created_at}>{timestamp}</time>
        </td>
        <td
          className={cn(
            "text-right text-xs tabular-nums wrap-anywhere @2xl:text-[13px]",
            run.cost_unknown && "text-warning",
          )}
        >
          {run.cost_unknown ? "待对账" : `¥${run.cost_cny}`}
        </td>
        <td className="col-start-3 row-start-1 text-right">
          <Button
            variant="ghost"
            size="compact"
            aria-expanded={expanded}
            aria-controls={expanded ? detailId : undefined}
            aria-label={`${expanded ? "收起" : "展开"} V${run.revision} ${timestamp} 执行详情`}
            className="gap-1 px-1 text-accent"
          >
            {expanded ? "收起" : "展开"}
            <ChevronDown className={cn("transition-transform", expanded && "rotate-180")} />
          </Button>
        </td>
      </tr>
      {expanded && (
        <tr id={detailId} className="block @2xl:table-row">
          <td
            colSpan={7}
            className="block space-y-2 border-t border-border p-3 text-xs wrap-anywhere @2xl:table-cell @2xl:border-t-0 @2xl:border-b"
          >
            <div className="flex flex-wrap gap-x-5 gap-y-1 text-secondary">
              <span>供应商 {run.provider}</span>
              {run.finished_at && <span>结束时间 {formatBeijingTime(run.finished_at)}</span>}
            </div>
            {run.compiled_prompt ? (
              <>
                <p className="font-medium">编译后的提示词</p>
                <pre className="max-h-72 overflow-auto rounded-md bg-surface-muted p-3 leading-5 whitespace-pre-wrap wrap-anywhere">
                  {run.compiled_prompt}
                </pre>
              </>
            ) : (
              <p className="text-secondary">暂无编译后的提示词</p>
            )}
          </td>
        </tr>
      )}
    </tbody>
  );
}

export function PromptRunsPanel({ template }: { template: PromptTemplate }) {
  const runs = useQuery({
    queryKey: ["prompt-runs", template.id],
    queryFn: ({ signal }) => listPromptRuns(template.id, signal),
  });
  const pagination = usePagination(runs.data?.items ?? [], "prompt.runs.page", template.id, 10);
  return (
    <div className="space-y-3 p-3 @md:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <PanelHeading as="h3" icon={ListChecks} className="text-sm">
            最近执行记录
          </PanelHeading>
          <Badge>{template.key}</Badge>
        </div>
        <Button size="compact" onClick={() => void runs.refetch()} loading={runs.isFetching}>
          <RefreshCw /> 刷新
        </Button>
      </div>
      {runs.isPending ? (
        <InlineLoading label="读取 AI 执行记录" />
      ) : runs.isError ? (
        <ReadFailure name="执行记录" retry={() => void runs.refetch()} />
      ) : runs.data.items.length ? (
        <table
          aria-label="执行日志"
          className="data-table block w-full table-fixed space-y-2 text-left @2xl:table @2xl:space-y-0"
        >
          <thead className="hidden bg-surface-muted text-xs text-secondary @2xl:table-header-group [&_th]:p-2 [&_th]:font-medium">
            <tr>
              <th scope="col" className="w-16">
                版本
              </th>
              <th scope="col" className="w-28">
                状态
              </th>
              <th scope="col">任务</th>
              <th scope="col" className="w-36">
                模型
              </th>
              <th scope="col" className="w-40">
                执行时间
              </th>
              <th scope="col" className="w-28 text-right">
                费用
              </th>
              <th scope="col" className="w-20 text-right">
                操作
              </th>
            </tr>
          </thead>
          {pagination.items.map((run) => (
            <RunRow key={run.id} run={run} templateKey={template.key} />
          ))}
        </table>
      ) : (
        <EmptyState compact title="暂无实际运行记录" />
      )}
      <Pagination {...pagination.controls} />
    </div>
  );
}
