import { Link } from "react-router-dom";
import { TaskResultText } from "./TaskResultText";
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
  compactTaskSummary,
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
    <div className="flex min-w-0 items-center gap-1">
      <code title={value} className="min-w-0 truncate font-mono text-xs leading-5 text-ink">
        {value.length > 16 ? value.slice(0, 8) + "…" : value}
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
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs tabular-nums text-secondary">
          <span>{context?.scope || "未登记具体处理范围"}</span>
          {context?.live_session_id && context.playback_start_ms != null && (
            <Link
              className="font-medium text-accent hover:underline"
              to={`/live/${context.live_session_id}`}
              state={{ taskSession: context.live_session_id, taskStart: context.playback_start_ms }}
            >
              定位分片
            </Link>
          )}
        </div>
      </div>
    </section>
  );
}

function duration(attempt: Attempt) {
  const ms = attempt.duration_ms;
  if (ms == null) return null;
  return ms < 1000 ? `${ms} 毫秒` : `${ms / 1000} 秒`;
}

function TaskSummary({ task, latest }: { task: Task; latest: Attempt | undefined }) {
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
      {(showProgress || (!failed && (task.reason || task.missing_inputs.length > 0))) && (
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
          {!failed && (task.reason || task.missing_inputs.length > 0) && (
            <div
              className={cn(
                "mt-4 flex items-start gap-2 rounded-[6px] border px-3 py-2.5 text-sm",
                task.missing_inputs.length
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
      <dl className="space-y-3 px-4 pb-4 pt-3 text-sm tabular-nums">
        {[
          ["尝试次数", task.attempt_no ? `${task.attempt_no} 次` : "尚未开始"],
          [task.attempt_no > 1 ? "最近一次耗时" : "执行耗时", latest && duration(latest)],
          ["开始时间", latest?.started_at && formatBeijingTime(latest.started_at)],
          ["结束时间", latest?.ended_at && formatBeijingTime(latest.ended_at)],
          ["最近更新", latest?.ended_at !== task.updated_at && formatBeijingTime(task.updated_at)],
          ["可调度时间", !terminal && formatBeijingTime(task.available_at)],
        ].map(
          ([label, value]) =>
            value && (
              <div key={String(label)} className="flex flex-wrap justify-between gap-x-2 gap-y-1">
                <dt className="text-secondary">{label}</dt>
                <dd className="font-medium text-ink">{value}</dd>
              </div>
            ),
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
          <span className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary tabular-nums">
            {attempt.started_at && (
              <time dateTime={attempt.started_at}>{formatBeijingTime(attempt.started_at)}</time>
            )}
            {duration(attempt) && <span>耗时 {duration(attempt)}</span>}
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
        {attempt.ended_at && (
          <div className="col-span-full">结束 {formatBeijingTime(attempt.ended_at)}</div>
        )}
      </dl>
    </details>
  );
}

function useAttempts(taskId: string) {
  return useInfiniteQuery({
    queryKey: queryKeys.attempts(taskId),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listAttempts(taskId, signal, pageParam),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
}

function ExecutionHistory({
  taskId,
  history,
}: {
  taskId: string;
  history: ReturnType<typeof useAttempts>;
}) {
  const pagination = useCursorPagination(
    "task.attempts.page",
    taskId,
    history.data?.pages.length ?? 0,
    history,
  );
  const attempts = cursorPageItems(history.data?.pages ?? [], pagination.page);
  return (
    <section
      className="surface-panel relative flex min-w-0 flex-1 flex-col overflow-clip"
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
          <Pagination sticky {...pagination.controls} />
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
  const correction = task.kind === "live_segment.correct";
  const unchanged = result && result.source_text === result.text;
  const summary = edits?.length
    ? `已采纳 ${edits.length} 处修改`
    : unchanged
      ? "未发生修改"
      : task.context?.result_summary
        ? compactTaskSummary(task.context.result_summary)
        : null;
  const editPage = usePagination(edits ?? [], "task.edits.page", task.id, 10);
  const versionPage = usePagination(
    versions.map((id, index) => ({ id, index })),
    "task.outputs.page",
    task.id,
    10,
  );
  return (
    <section
      className="surface-panel flex min-w-0 flex-1 flex-col overflow-clip"
      aria-label="实际处理结果"
    >
      <PanelTitle
        icon={PackageCheck}
        title={correction ? "校对结果" : "实际处理结果"}
        summary={
          <div className="flex flex-wrap items-center justify-end gap-2 text-xs">
            {summary && (
              <span className={cn("break-words", edits?.length ? "text-accent" : "text-secondary")}>
                {summary}
              </span>
            )}
            {resultUrl && (
              <a
                href={resultUrl}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-xs text-accent hover:underline"
              >
                打开结果资源 <ExternalLink aria-hidden className="size-3.5" />
              </a>
            )}
          </div>
        }
      />
      <div className="flex-1 space-y-3 p-4 text-sm">
        {result && (
          <div className="space-y-4">
            <TaskResultText
              key={result.version_id}
              result={result}
              label={
                correction
                  ? "校对后逐字稿"
                  : task.kind === "live_segment.asr"
                    ? "原始转写"
                    : "结果正文"
              }
            />
            {edits && edits.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-xs font-medium text-secondary">修改明细</h3>
                {editPage.items.map((edit, index) => (
                  <div
                    key={`${editPage.controls.page}-${index}`}
                    className="border-t border-border py-2"
                  >
                    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 break-all">
                      <del className="text-danger">{edit.original}</del>
                      <span aria-hidden="true">→</span>
                      <span className="font-medium text-success">{edit.replacement || "删除"}</span>
                    </div>
                    {edit.reason && (
                      <p className="mt-1 break-words text-xs text-secondary">{edit.reason}</p>
                    )}
                  </div>
                ))}
                <Pagination sticky {...editPage.controls} />
              </div>
            )}
          </div>
        )}
        {!result && task.context?.result_preview && (
          <p className="whitespace-pre-wrap break-words text-sm leading-6">
            {task.context.result_preview}
          </p>
        )}
        {!versions.length && !result && !task.context?.result_preview && !resultUrl && !summary && (
          <p className="text-sm text-secondary">{terminal ? "暂无结果版本" : "等待任务产出结果"}</p>
        )}
        {versions.length > 0 && (
          <details className="group/versions border-t border-border">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 pt-3 text-xs font-medium text-secondary">
              结果版本（{versions.length} 个）
              <ChevronDown
                aria-hidden
                className="size-4 transition-transform group-open/versions:rotate-180"
              />
            </summary>
            <ul className="mt-2 space-y-2">
              {versionPage.items.map(({ id, index }) => (
                <li
                  key={id}
                  className="flex min-w-0 flex-wrap items-center justify-between gap-2 text-xs text-secondary"
                >
                  <span>版本 {index + 1}</span>
                  <CopyableReference label={`结果版本 ${index + 1} ID`} value={id} />
                </li>
              ))}
            </ul>
            <Pagination sticky {...versionPage.controls} />
          </details>
        )}
      </div>
    </section>
  );
}

function TaskTechnical({ task }: { task: Task }) {
  return (
    <details className="surface-panel group p-4 text-sm">
      <summary className="flex cursor-pointer list-none items-center justify-between font-semibold">
        技术详情{" "}
        <ChevronDown
          aria-hidden
          className="size-4 text-muted transition-transform group-open:rotate-180"
        />
      </summary>
      <dl className="mt-4 space-y-3 text-xs text-secondary [&>div]:flex [&>div]:flex-wrap [&>div]:items-center [&>div]:justify-between [&>div]:gap-2">
        <div>
          <dt>任务类型</dt>
          <dd className="break-all font-mono">{task.kind}</dd>
        </div>
        <div>
          <dt>任务 ID</dt>
          <dd>
            <CopyableReference label="完整任务 ID" value={task.id} />
          </dd>
        </div>
        {task.content_id && (
          <div>
            <dt>关联内容 ID</dt>
            <dd>
              <CopyableReference label="关联内容 ID" value={task.content_id} />
            </dd>
          </div>
        )}
        <div>
          <dt>任务版本</dt>
          <dd>第 {task.revision} 版</dd>
        </div>
        <div>
          <dt>允许取消</dt>
          <dd>{task.cancel_allowed ? "是" : "否"}</dd>
        </div>
        <div>
          <dt>状态码</dt>
          <dd className="font-mono">{task.state}</dd>
        </div>
      </dl>
    </details>
  );
}

export function TaskPanels({ task }: { task: Task }) {
  const history = useAttempts(task.id);
  const latest = history.data?.pages[0]?.items.find(
    (attempt) => attempt.attempt_no === task.attempt_no,
  );
  const failed = task.state === "FAILED" || task.state === "PARTIAL_SUCCESS";
  const reason = task.reason && (reasonLabels.get(task.reason) ?? task.reason);
  return (
    <>
      {failed && (
        <section
          role="alert"
          className="flex items-start gap-3 rounded-lg border border-danger/25 bg-danger/5 p-4 text-sm text-danger"
        >
          <CircleAlert aria-hidden className="mt-0.5 size-4 shrink-0" />
          <div className="min-w-0 space-y-1 break-words">
            <p className="font-semibold">
              {task.state === "FAILED" ? "任务执行失败" : "任务仅部分完成"}
            </p>
            {reason && <p>状态说明：{reason}</p>}
            {latest?.error_code && latest.error_code !== reason && (
              <p>最近一次错误码：{latest.error_code}</p>
            )}
            {task.missing_inputs.length > 0 && <p>缺失输入：{task.missing_inputs.join("、")}</p>}
            {!reason && !latest?.error_code && !task.missing_inputs.length && (
              <p>未记录具体原因，请检查执行记录。</p>
            )}
          </div>
        </section>
      )}
      <div className="grid items-start gap-4 @4xl:grid-cols-[minmax(0,7fr)_minmax(19rem,3fr)]">
        <div className="min-w-0 space-y-4">
          <TaskContent task={task} />
          <TaskOutputs task={task} />
        </div>
        <div className="min-w-0 space-y-4">
          <TaskSummary task={task} latest={latest} />
          <ExecutionHistory history={history} taskId={task.id} />
          <TaskTechnical task={task} />
        </div>
      </div>
    </>
  );
}
