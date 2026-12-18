import { useInfiniteQuery } from "@tanstack/react-query";
import {
  Bot,
  Check,
  ChevronDown,
  CircleAlert,
  Copy,
  History,
  ListChecks,
  SlidersHorizontal,
} from "lucide-react";
import { useState } from "react";
import { queryKeys } from "../api/queryKeys";
import { listAttempts, type Attempt, type Task } from "../api/tasks";
import { PlatformLogo } from "../components/PlatformLogo";
import { RowSkeletons } from "../components/Loading";
import { RefreshLine } from "../components/ui/skeleton";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { cn, formatBeijingTime } from "../lib/utils";
import { taskPlatform, taskTitle } from "./taskPresentation";

export function TaskIdentifier({ id }: { id: string }) {
  const [feedback, setFeedback] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(id);
      setFeedback("已复制");
    } catch {
      setFeedback("请手动复制");
    }
  }
  return (
    <div className="flex min-w-0 items-center gap-1">
      <span className="min-w-0 select-all truncate font-mono" title={id}>
        {id}
      </span>
      <Button
        className="size-6 [&_svg]:size-3.5"
        size="iconCompact"
        variant="ghost"
        title="复制任务 ID"
        aria-label="复制任务 ID"
        onClick={() => void copy()}
        onBlur={() => setFeedback("")}
      >
        {feedback === "已复制" ? (
          <Check aria-hidden className="text-success" />
        ) : (
          <Copy aria-hidden />
        )}
      </Button>
      <span role="status" className="shrink-0">
        {feedback}
      </span>
    </div>
  );
}

const reasonLabels = new Map([
  ["task_created", "任务已创建"],
  ["worker_running", "正在执行任务"],
  ["pause_requested", "已请求暂停"],
  ["user_paused", "用户已暂停任务"],
  ["user_resumed", "用户已恢复任务"],
  ["cancel_requested", "用户已请求取消"],
  ["awaiting_authorization", "等待平台授权验证"],
  ["platform_auth_verified", "平台授权已通过验证"],
  ["manual_retry", "用户已发起重试"],
  ["dependencies_ready", "依赖项已就绪"],
  ["success_dependencies_active", "正在等待前置任务完成"],
  ["success_dependency_not_successful", "前置任务未成功完成"],
]);

export function TaskSummary({ task }: { task: Task }) {
  const platform = taskPlatform(task.kind);
  const Icon = task.kind.startsWith("ai.") ? Bot : ListChecks;
  const title = taskTitle(task.kind);
  const percent = task.progress === null ? null : Math.round(task.progress * 100);
  const failed = task.state === "FAILED" || task.state === "PARTIAL_SUCCESS";
  return (
    <section className="surface-panel min-w-0 p-4 @lg:p-5" aria-label="执行概况">
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          {platform ? (
            <PlatformLogo platform={platform} />
          ) : (
            <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-accent-soft text-accent">
              <Icon className="size-5" aria-hidden />
            </span>
          )}
          <div className="min-w-0">
            <h2 className="break-all text-base font-semibold">{title}</h2>
            {title !== task.kind && (
              <div className="mt-0.5 font-mono text-xs text-muted">{task.kind}</div>
            )}
          </div>
        </div>
        <div className="shrink-0 text-right">
          <span className="text-xs text-muted">执行进度</span>
          <div
            className={cn(
              "font-semibold tabular-nums",
              percent === null ? "text-sm text-secondary" : "text-xl",
            )}
          >
            {percent === null
              ? task.state === "RUNNING"
                ? "进度未知"
                : "暂无数据"
              : String(percent) + "%"}
          </div>
        </div>
      </div>
      {percent === null && task.state === "RUNNING" && (
        <div role="progressbar" aria-label="执行进度" className="fi-track mt-4 h-1.5" />
      )}
      {percent !== null && (
        <div
          role="progressbar"
          aria-label="执行进度"
          aria-valuenow={percent}
          className="mt-4 h-1.5 overflow-hidden rounded-full bg-surface-muted"
        >
          <div
            className={cn(
              "h-full rounded-full transition-[width]",
              task.state === "SUCCESS" ? "bg-success" : failed ? "bg-danger" : "bg-accent",
            )}
            style={{ width: String(percent) + "%" }}
          />
        </div>
      )}
      <dl className="mt-4 flex flex-wrap gap-x-8 gap-y-2 text-xs text-secondary">
        <div className="flex gap-2">
          <dt>尝试次数</dt>
          <dd className="font-medium text-ink">{task.attempt_no} 次</dd>
        </div>
        <div className="flex flex-wrap gap-2">
          <dt>最近更新（北京时间）</dt>
          <dd className="tabular-nums text-ink">{formatBeijingTime(task.updated_at)}</dd>
        </div>
      </dl>
      {(task.reason || task.missing_inputs.length > 0) && (
        <div
          className={cn(
            "mt-4 flex items-start gap-2 rounded-lg p-3 text-sm",
            failed || task.missing_inputs.length
              ? "bg-warning/10 text-warning"
              : "bg-surface-muted text-secondary",
          )}
        >
          <CircleAlert aria-hidden className="mt-0.5 size-4 shrink-0" />
          <div className="min-w-0 space-y-1 break-all">
            {task.reason && <p>状态说明：{reasonLabels.get(task.reason) ?? task.reason}</p>}
            {task.missing_inputs.length > 0 && <p>缺失输入：{task.missing_inputs.join("、")}</p>}
          </div>
        </div>
      )}
    </section>
  );
}

const attemptLabels: Record<string, string> = {
  RUNNING: "执行中",
  SUCCEEDED: "执行成功",
  FAILED: "执行失败",
  LOST: "失去连接",
  CANCELLED: "已取消",
  ABORTED: "已中止",
};

function AttemptRow({ attempt }: { attempt: Attempt }) {
  const failed = !!attempt.error_code || ["FAILED", "ABORTED", "LOST"].includes(attempt.state);
  return (
    <details className="group min-w-0">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-4 hover:bg-surface-muted/60 focus-visible:outline-offset-[-2px] @lg:px-5 [&::-webkit-details-marker]:hidden">
        <span className="min-w-0 flex-1 space-y-1.5">
          <span className="flex flex-wrap items-center gap-2 text-sm font-medium">
            第 {attempt.attempt_no} 次尝试
            <Badge
              className={cn(
                failed
                  ? "text-danger border-danger/20 bg-danger/5"
                  : attempt.state === "SUCCEEDED"
                    ? "text-success border-success/20 bg-success/5"
                    : attempt.state === "RUNNING"
                      ? "text-accent bg-accent-soft"
                      : "",
              )}
            >
              {attemptLabels[attempt.state] ?? attempt.state}
            </Badge>
          </span>
          <span className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-secondary tabular-nums">
            <span>
              <span className="mr-2 text-muted">开始</span>
              {attempt.started_at ? formatBeijingTime(attempt.started_at) : "未记录"}
            </span>
            <span>
              <span className="mr-2 text-muted">结束</span>
              {attempt.ended_at
                ? formatBeijingTime(attempt.ended_at)
                : attempt.state === "RUNNING"
                  ? "执行中"
                  : "未记录"}
            </span>
          </span>
          {attempt.error_code && (
            <span className="block break-all font-mono text-xs text-danger">
              错误码 {attempt.error_code}
            </span>
          )}
        </span>
        <ChevronDown
          aria-hidden
          className="size-4 shrink-0 text-muted transition-transform group-open:rotate-180"
        />
      </summary>
      <dl className="mx-4 mb-4 space-y-2 rounded-md bg-surface-muted p-3 text-xs text-secondary @lg:mx-5">
        <div>
          <dt>执行 ID</dt>
          <dd className="mt-1 select-all break-all font-mono">{attempt.id}</dd>
        </div>
        <div className="flex gap-3">
          <dt>状态码</dt>
          <dd className="break-all font-mono">{attempt.state}</dd>
        </div>
      </dl>
    </details>
  );
}

export function ExecutionHistory({ taskId }: { taskId: string }) {
  const history = useInfiniteQuery({
    queryKey: queryKeys.attempts(taskId),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listAttempts(taskId, signal, pageParam),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const attempts = [
    ...new Map(
      history.data?.pages.flatMap((p) => p.items.map((item) => [item.id, item] as const)),
    ).values(),
  ];
  return (
    <section className="surface-panel relative min-w-0 overflow-hidden">
      <RefreshLine active={history.isRefetching} />
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-4 @lg:px-5">
        <div className="flex items-center gap-2">
          <History aria-hidden className="size-4 text-accent" />
          <h2 className="font-semibold">执行记录</h2>
          {history.data && (
            <Badge>
              {attempts.length}
              {history.hasNextPage ? "+" : ""}
            </Badge>
          )}
        </div>
        <span className="text-xs text-muted">北京时间</span>
      </div>
      {history.isPending ? (
        <RowSkeletons label="正在读取执行记录" layout="history" />
      ) : (
        <>
          {history.isError && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-2 p-4 text-sm text-danger"
            >
              {history.isFetchNextPageError ? "更多记录加载失败" : "执行记录加载失败"}
              <Button
                size="compact"
                loading={history.isFetching}
                onClick={() =>
                  void (history.isFetchNextPageError ? history.fetchNextPage() : history.refetch())
                }
              >
                重试
              </Button>
            </div>
          )}
          {!history.isError && attempts.length === 0 && (
            <p className="px-4 py-10 text-center text-sm text-secondary">暂无执行记录</p>
          )}
          <div className="divide-y divide-border">
            {attempts.map((attempt) => (
              <AttemptRow attempt={attempt} key={attempt.id} />
            ))}
          </div>
          {history.hasNextPage && !history.isError && (
            <Button
              className="w-full"
              variant="ghost"
              disabled={history.isFetching}
              loading={history.isFetchingNextPage}
              loadingLabel="加载中"
              onClick={() => void history.fetchNextPage()}
            >
              加载更多记录
            </Button>
          )}
        </>
      )}
    </section>
  );
}

export function TaskInfo({ task }: { task: Task }) {
  return (
    <section className="surface-panel min-w-0 p-4 @lg:p-5">
      <h2 className="flex items-center gap-2 font-semibold">
        <SlidersHorizontal className="size-4 text-accent" aria-hidden />
        任务信息
      </h2>
      <dl className="mt-4 space-y-3 text-sm">
        {[
          ["可用时间（北京时间）", formatBeijingTime(task.available_at)],
          ["任务版本", String(task.revision)],
          ["允许取消", task.cancel_allowed ? "是" : "否"],
          ["关联内容", task.content_id ?? "无"],
          ["结果版本", task.result_version_ids.join("、") || "暂无"],
        ].map(([label, value]) => (
          <div key={label} className="flex flex-wrap justify-between gap-x-2 gap-y-1">
            <dt className="text-secondary">{label}</dt>
            <dd
              className={cn(
                "min-w-0 break-all font-medium tabular-nums",
                (label === "结果版本" || label === "关联内容") &&
                  value &&
                  value.length > 12 &&
                  "font-mono text-xs select-all",
              )}
            >
              {value}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
