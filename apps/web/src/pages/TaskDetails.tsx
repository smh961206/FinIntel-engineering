import { Pagination } from "../components/Pagination";
import { cursorPageItems, useCursorPagination, usePagination } from "../lib/usePagination";
import { ReadFailure } from "../components/ReadFailure";
import { PanelTitle } from "../components/PanelHeader";
import { useInfiniteQuery } from "@tanstack/react-query";
import {
  Activity,
  ChevronDown,
  CircleAlert,
  ExternalLink,
  History,
  FileText,
  PackageCheck,
} from "lucide-react";
import { useState } from "react";
import { queryKeys } from "../api/queryKeys";
import { listAttempts, type Attempt, type Task } from "../api/tasks";
import { RowSkeletons } from "../components/Loading";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { RefreshLine } from "../components/ui/skeleton";
import { Badge, StatusBadge } from "../components/ui/badge";
import { terminalTaskStates } from "../components/taskStatus";
import { cn, formatBeijingTime } from "../lib/utils";
import {
  safeResultUrl,
  taskProgressLabel,
  taskSource,
  taskStateDescription,
} from "./taskPresentation";

export function TaskIdentifier({ id }: { id: string }) {
  const [manual, setManual] = useState<string | null>(null);
  return (
    <div className="inline-flex min-w-0 items-center gap-0.5">
      <span className="min-w-0 truncate font-mono tabular-nums" title={id}>
        #{id.slice(0, 8)}
      </span>
      <CopyValue
        label="任务 ID"
        value={id}
        compact
        className="size-6 rounded-md [&_svg]:size-3.5"
        onBlocked={setManual}
      />
      <ManualCopy text={manual} close={() => setManual(null)} />
    </div>
  );
}

function CopyableReference({ label, value }: { label: string; value: string }) {
  const [manual, setManual] = useState<string | null>(null);
  return (
    <div className="flex min-w-0 items-center gap-1 rounded-[6px] border border-border bg-surface-muted/45 px-2 py-1.5">
      <code className="min-w-0 flex-1 break-all font-mono text-xs leading-5 text-ink select-all">
        {value}
      </code>
      <CopyValue
        label={label}
        value={value}
        compact
        className="size-6 rounded-md [&_svg]:size-3.5"
        onBlocked={setManual}
      />
      <ManualCopy text={manual} close={() => setManual(null)} />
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

export function TaskContent({ task }: { task: Task }) {
  const context = task.context;
  const source = taskSource(task);
  return (
    <section
      className="surface-panel @container flex min-w-0 flex-col overflow-hidden"
      aria-label="任务内容"
    >
      <PanelTitle
        icon={FileText}
        title="任务内容"
        summary={
          context?.simulated === true ? (
            <Badge className="border-warning/35 text-warning">模拟结果</Badge>
          ) : undefined
        }
        link={
          context?.live_session_id
            ? { to: `/live/${context.live_session_id}`, label: "查看直播详情" }
            : undefined
        }
      />
      <div className="space-y-2 px-4 py-3 text-sm">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <span className="font-medium text-ink">
            {context?.content_title || (task.content_id ? "关联内容名称未获取" : "未关联内容")}
          </span>
          {source && <span className="text-xs text-muted">{source}</span>}
        </div>
        <p className="text-xs tabular-nums text-secondary">
          {context?.scope || "未登记具体处理范围"}
        </p>
      </div>
    </section>
  );
}

export function TaskSummary({ task }: { task: Task }) {
  const terminal = terminalTaskStates.includes(task.state);
  const percent = task.progress === null ? null : Math.round(task.progress * 100);
  const failed = task.state === "FAILED" || task.state === "PARTIAL_SUCCESS";
  const showProgress = !terminal || (percent !== null && percent < 100);
  return (
    <section
      className="surface-panel @container flex min-w-0 flex-col overflow-hidden"
      aria-label="执行概况"
    >
      <PanelTitle icon={Activity} title="执行概况" />
      {(showProgress || task.reason || task.missing_inputs.length > 0) && (
        <div className="flex flex-1 flex-col justify-between p-4">
          {showProgress && (
            <div className="flex items-start justify-between gap-3">
              <p className="min-w-0 text-sm leading-6 text-secondary">
                {taskStateDescription(task)}
              </p>
              <div className="shrink-0 text-right tabular-nums">
                <div
                  className={cn(
                    "font-semibold",
                    percent === null
                      ? "text-base text-secondary"
                      : "text-2xl leading-none text-ink",
                  )}
                >
                  {taskProgressLabel(task)}
                </div>
                {percent !== null && <div className="mt-1 text-[11px] text-muted">完成度</div>}
              </div>
            </div>
          )}
          {percent === null && task.state === "RUNNING" && (
            <div role="progressbar" aria-label="执行进度" className="fi-track mt-4 h-1.5" />
          )}
          {showProgress && percent !== null && (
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
          {(task.reason || task.missing_inputs.length > 0) && (
            <div
              className={cn(
                "mt-4 flex items-start gap-2 rounded-[6px] border px-3 py-2.5 text-sm",
                failed || task.missing_inputs.length
                  ? "border-warning/20 bg-warning/10 text-warning"
                  : "border-border bg-surface-muted/60 text-secondary",
              )}
            >
              <CircleAlert aria-hidden className="mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 space-y-1 break-all">
                {task.reason && <p>状态说明：{reasonLabels.get(task.reason) ?? task.reason}</p>}
                {task.missing_inputs.length > 0 && (
                  <p>缺失输入：{task.missing_inputs.join("、")}</p>
                )}
              </div>
            </div>
          )}
        </div>
      )}
      <dl className="grid grid-cols-[repeat(auto-fit,minmax(5rem,1fr))] gap-x-4 gap-y-3 border-t border-border bg-surface-muted/45 p-4 text-sm">
        {(!terminal || task.attempt_no > 1) && (
          <div className="min-w-0">
            <dt className="text-xs text-secondary">尝试次数</dt>
            <dd className="mt-1 font-medium text-ink tabular-nums">
              {task.attempt_no === 0 ? "尚未开始" : `${task.attempt_no} 次`}
            </dd>
          </div>
        )}
        <div className="min-w-0">
          <dt className="text-xs text-secondary">最近更新</dt>
          <dd className="mt-1 font-medium text-ink tabular-nums">
            <time dateTime={task.updated_at}>{formatBeijingTime(task.updated_at)}</time>
          </dd>
        </div>
        {!terminal && (
          <div className="min-w-0">
            <dt className="text-xs text-secondary">可调度时间</dt>
            <dd className="mt-1 font-medium text-ink tabular-nums">
              <time dateTime={task.available_at}>{formatBeijingTime(task.available_at)}</time>
            </dd>
          </div>
        )}
      </dl>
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
      <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-3 transition-colors hover:bg-surface-muted/60 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent [&::-webkit-details-marker]:hidden">
        <span className="min-w-0 flex-1 space-y-1.5">
          <span className="flex flex-wrap items-center gap-2 text-sm font-medium">
            第 {attempt.attempt_no} 次尝试
            <StatusBadge
              tone={
                failed
                  ? "danger"
                  : attempt.state === "SUCCEEDED"
                    ? "success"
                    : attempt.state === "RUNNING"
                      ? "accent"
                      : "neutral"
              }
            >
              {attemptLabels[attempt.state] ?? attempt.state}
            </StatusBadge>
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
      <dl className="mx-4 mb-4 grid gap-3 rounded-[6px] bg-surface-muted/60 p-3 text-xs text-secondary @lg:mx-5 @sm:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0">
          <dt>执行 ID</dt>
          <dd className="mt-1.5">
            <CopyableReference label="执行 ID" value={attempt.id} />
          </dd>
        </div>
        <div className="min-w-0">
          <dt>状态码</dt>
          <dd className="mt-1.5 break-all rounded-[6px] border border-border bg-surface px-2 py-1.5 font-mono leading-5 text-ink">
            {attempt.state}
          </dd>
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
  const pagination = useCursorPagination(
    "task.attempts.page",
    taskId,
    history.data?.pages.length ?? 0,
    history,
  );
  const attempts = cursorPageItems(history.data?.pages ?? [], pagination.page);
  return (
    <section
      className="surface-panel relative flex min-w-0 flex-1 flex-col overflow-hidden"
      aria-label="执行记录"
    >
      <RefreshLine active={history.isRefetching} />
      <PanelTitle
        icon={History}
        title="执行记录"
        summary={
          history.data && (
            <Badge>
              {attempts.length}
              {history.hasNextPage ? "+" : ""}
            </Badge>
          )
        }
      />
      {history.isPending ? (
        <RowSkeletons label="正在读取执行记录" layout="history" />
      ) : (
        <>
          {history.isError && !history.isFetchNextPageError && (
            <div className="px-4 py-2">
              <ReadFailure
                name="执行记录"
                stale={history.isRefetchError}
                message="执行记录加载失败"
                retrying={history.isFetching}
                retry={() => void history.refetch()}
              />
            </div>
          )}
          {!history.isError && attempts.length === 0 && (
            <p className="grid flex-1 place-items-center px-4 py-10 text-center text-sm text-secondary">
              暂无执行记录
            </p>
          )}
          <div className="divide-y divide-border">
            {attempts.map((attempt) => (
              <AttemptRow attempt={attempt} key={attempt.id} />
            ))}
          </div>
          <Pagination {...pagination.controls} />
        </>
      )}
    </section>
  );
}

export function TaskOutputs({ task }: { task: Task }) {
  const terminal = terminalTaskStates.includes(task.state);
  const resultUrl = safeResultUrl(task.result_resource_url);
  const versions = task.result_version_ids;
  const result = task.context?.result_detail;
  const edits = result?.edits;
  const editPage = usePagination(edits ?? [], "task.edits.page", task.id, 10);
  const versionPage = usePagination(
    versions.map((id, index) => ({ id, index })),
    "task.outputs.page",
    task.id,
    10,
  );
  return (
    <section
      className="surface-panel flex min-w-0 flex-1 flex-col overflow-hidden"
      aria-label="实际处理结果"
    >
      <PanelTitle
        icon={PackageCheck}
        title="实际处理结果"
        summary={
          resultUrl && (
            <a
              href={resultUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-xs text-accent hover:underline"
            >
              打开结果资源 <ExternalLink aria-hidden className="size-3.5" />
            </a>
          )
        }
      />
      <div className="flex-1 space-y-3 p-4 text-sm">
        {task.context?.result_summary && !edits?.length && (
          <div className="rounded-lg border border-border bg-surface-muted/45 px-3 py-3">
            <p className="break-words font-semibold text-ink">
              {task.context.result_summary === "采纳 0 处校对修改"
                ? "本次未采纳校对修改"
                : task.context.result_summary}
            </p>
          </div>
        )}
        {result && (
          <div className="space-y-4">
            <div className="min-w-0">
              <h3 className="mb-2 text-xs font-medium text-secondary">
                {task.kind === "live_segment.correct"
                  ? "校对后逐字稿"
                  : task.kind === "live_segment.asr"
                    ? "原始转写"
                    : "结果正文"}
              </h3>
              <p className="whitespace-pre-wrap break-words rounded-lg border border-border px-3 py-3 leading-7 text-ink">
                {result.text || "结果正文为空"}
              </p>
            </div>
            {result.source_text !== null && result.source_text !== result.text && (
              <details className="rounded-lg border border-border px-3 py-2">
                <summary className="cursor-pointer font-medium text-secondary">
                  查看原始转写
                </summary>
                <p className="mt-2 whitespace-pre-wrap break-words leading-7">
                  {result.source_text}
                </p>
              </details>
            )}
            {result.source_text !== null && result.source_text === result.text && (
              <p className="text-xs text-secondary">校对前后文字一致。</p>
            )}
            {edits && edits.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-xs font-medium text-secondary">
                  采纳 {edits.length} 处校对修改
                </h3>
                {editPage.items.map((edit, index) => (
                  <div
                    key={`${editPage.controls.page}-${index}`}
                    className="rounded-lg border border-border p-3"
                  >
                    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 break-all">
                      <del className="text-danger">{edit.original}</del>
                      <span aria-hidden="true">→</span>
                      <span className="font-medium text-success">{edit.replacement || "删除"}</span>
                    </div>
                    <p className="mt-1 break-words text-xs text-secondary">{edit.reason}</p>
                  </div>
                ))}
                <Pagination {...editPage.controls} />
              </div>
            )}
          </div>
        )}
        {!result && task.context?.result_preview && (
          <p className="whitespace-pre-wrap break-words text-sm leading-6">
            {task.context.result_preview}
          </p>
        )}
        {!versions.length && (
          <div className="rounded-lg border border-dashed border-border px-3 py-3">
            <p className="text-xs font-medium text-secondary">暂无结果版本</p>
            <p className="mt-1 text-xs leading-5 text-muted">
              {terminal ? "该任务没有单独登记结果版本。" : "任务产出结果后，版本标识会显示在这里。"}
            </p>
          </div>
        )}
        <details className="group/versions overflow-hidden rounded-lg border border-border">
          <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2.5 text-sm font-medium transition-colors hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent [&::-webkit-details-marker]:hidden">
            <span>
              {versions.length > 0 ? `结果版本（${versions.length} 个）` : "任务信息与关联"}
            </span>
            <ChevronDown
              aria-hidden
              className="size-4 shrink-0 text-muted transition-transform group-open/versions:rotate-180"
            />
          </summary>
          <div className="space-y-3 border-t border-border bg-surface-muted/30 p-3">
            {task.content_id && (
              <div className="min-w-0">
                <p className="mb-1.5 text-xs text-secondary">关联内容 ID</p>
                <CopyableReference label="关联内容 ID" value={task.content_id} />
              </div>
            )}
            {versions.length > 0 && (
              <ul className="space-y-2">
                {versionPage.items.map(({ id, index }) => (
                  <li key={id} className="min-w-0">
                    <p className="mb-1.5 text-xs text-secondary">版本 {index + 1}</p>
                    <CopyableReference label={`结果版本 ${index + 1} ID`} value={id} />
                  </li>
                ))}
              </ul>
            )}
            <Pagination {...versionPage.controls} />
            <TaskInfo task={task} />
          </div>
        </details>
      </div>
    </section>
  );
}

function TaskInfo({ task }: { task: Task }) {
  return (
    <section className="border-t border-border pt-3" aria-label="任务信息">
      <dl className="grid grid-cols-2 gap-3 text-sm">
        {[
          ["任务版本", `第 ${task.revision} 版`],
          ["允许取消", task.cancel_allowed ? "是" : "否"],
        ].map(([label, value]) => (
          <div key={label} className="min-w-0">
            <dt className="text-xs text-secondary">{label}</dt>
            <dd className="mt-1 break-words font-medium text-ink tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
