import { usePlatformAuthPanel } from "../components/platformAuthContext";
import { Button } from "../components/ui/button";
import {
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { needsReconciliation, safeErrorCode, taskGuidance, visibleSession } from "./taskGuidance";
import { TaskTraceContent } from "./TaskTrace";
import { taskBill } from "./taskBill";
import { Link } from "react-router-dom";
import { TaskResultText } from "./TaskResultText";
import { Pagination } from "../components/Pagination";
import { cursorPageItems, useCursorPagination, usePagination } from "../lib/usePagination";
import { ReadFailure } from "../components/ReadFailure";
import { PanelHeading, PanelTitle } from "../components/PanelHeader";
import { useInfiniteQuery } from "@tanstack/react-query";
import {
  Activity,
  CodeXml,
  FilePenLine,
  Files,
  ChevronDown,
  CircleAlert,
  ExternalLink,
  History,
  GitFork,
  Layers,
  ListOrdered,
  ReceiptText,
  ListTree,
  ArrowUpRight,
  PackageCheck,
} from "lucide-react";
import { type KeyboardEvent as ReactKeyboardEvent, useState } from "react";
import { queryKeys } from "../api/queryKeys";
import { listAttempts, type Attempt, type Task } from "../api/tasks";
import { RowSkeletons } from "../components/Loading";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { RefreshLine } from "../components/ui/skeleton";
import { Badge, StatusBadge } from "../components/ui/badge";
import { cn, formatBeijingTime } from "../lib/utils";
import {
  compactTaskSummary,
  safeResultUrl,
  taskPlatform,
  taskProgressLabel,
  taskTitle,
  taskStatusInfo,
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

function duration(attempt: Attempt) {
  const ms = attempt.duration_ms;
  if (ms == null) return null;
  return ms < 1000 ? `${ms} 毫秒` : `${ms / 1000} 秒`;
}

interface ExecutionProps {
  task: Task;
  latest: Attempt | undefined;
}

function TaskAdvice({ task, error }: { task: Task; error: string | null }) {
  const { setPanel } = usePlatformAuthPanel();
  const guidance = taskGuidance(task, error);
  if (!guidance) return null;
  const { destination, advice } = guidance;
  const session = visibleSession(task);
  const path =
    destination === "用量与费用"
      ? "/settings/billing"
      : destination === "外部服务"
        ? "/settings/providers"
        : destination === "提示词工程"
          ? "/prompts"
          : destination === "直播详情" && session
            ? "/live/" + session
            : null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
      <p className="min-w-0 flex-1 basis-64 break-words text-sm leading-6 text-secondary">
        <span className="mr-2 font-medium text-ink">处理建议</span>
        {advice}
      </p>
      {destination === "平台授权" ? (
        <Button
          type="button"
          size="compact"
          aria-haspopup="dialog"
          onClick={() => setPanel(task.context?.platform ?? taskPlatform(task.kind) ?? "all")}
        >
          前往处理 · 平台授权
          <ArrowUpRight aria-hidden />
        </Button>
      ) : (
        path && (
          <Button size="compact" asChild>
            <Link to={path}>
              前往处理 · {destination}
              <ArrowUpRight aria-hidden />
            </Link>
          </Button>
        )
      )}
    </div>
  );
}

function TaskStatus({ task, latest }: ExecutionProps) {
  const error = safeErrorCode(latest?.error_code);
  const { terminal, failed, retry, reconcile, reason, controlled, title } = taskStatusInfo(
    task,
    error,
  );
  const missing = task.missing_inputs.length > 0;
  const waiting = task.state.startsWith("WAITING_") || retry || missing || reconcile;
  const percent = task.progress === null ? null : Math.round(task.progress * 100);
  const showProgress = percent !== null && (!terminal || percent < 100);
  const working = task.state === "RUNNING" && !controlled;
  if (task.state === "SUCCESS" && !missing && !reason && !showProgress) return null;
  return (
    <section
      aria-label="任务状态"
      role={failed ? "alert" : undefined}
      className={cn(
        "surface-panel space-y-3 p-4 text-sm",
        failed
          ? "border-danger/25 bg-danger/5"
          : task.state === "PARTIAL_SUCCESS" || waiting
            ? "border-warning/30 bg-warning/5"
            : undefined,
      )}
    >
      <div className="flex items-center justify-between gap-3">
        <h2 className={cn("flex items-start gap-2 font-medium leading-6", failed && "text-danger")}>
          {failed || waiting ? (
            <CircleAlert aria-hidden className="mt-1 size-4 shrink-0" />
          ) : (
            <Activity aria-hidden className="mt-1 size-4 shrink-0 text-accent" />
          )}
          {title}
        </h2>
        {(showProgress || (percent === null && working)) && (
          <span
            className={cn(
              "shrink-0 tabular-nums",
              percent === null ? "text-secondary" : "text-xl font-semibold",
            )}
          >
            {taskProgressLabel(task)}
          </span>
        )}
      </div>
      {showProgress && (
        <div
          role="progressbar"
          aria-label="执行进度"
          aria-valuenow={percent}
          className="h-1.5 overflow-hidden rounded-full bg-surface-muted"
        >
          <div
            className={cn("h-full rounded-full", failed ? "bg-danger" : "bg-accent")}
            style={{ width: String(percent) + "%" }}
          />
        </div>
      )}
      {percent === null && working && (
        <div role="progressbar" aria-label="执行进度" className="fi-track h-1.5" />
      )}
      <div className="space-y-1 break-words text-secondary empty:hidden">
        {reason && <p>状态说明：{reason}</p>}
        {missing && <p>缺失输入：{task.missing_inputs.join("、")}</p>}
        {error && error !== reason && <p>最近一次错误码：{error}</p>}
        {retry && !reconcile && (
          <p className="font-medium tabular-nums text-ink">
            最早重试时间：{formatBeijingTime(task.available_at)}
          </p>
        )}
        {failed && !reason && !error && !missing && !reconcile && <p>请查看执行记录。</p>}
      </div>
      {task.state !== "SUCCESS" && <TaskAdvice task={task} error={error} />}
    </section>
  );
}

function TaskSummary({ task, latest }: ExecutionProps) {
  const elapsed = latest && duration(latest);
  const bill = taskBill(task);
  return (
    <section className="surface-panel min-w-0 space-y-3 px-4 py-3" aria-label="执行概况">
      <dl className="flex flex-wrap gap-x-5 gap-y-2 text-xs tabular-nums text-secondary">
        {[
          [task.attempt_no > 1 ? "最近一次耗时" : "执行耗时", elapsed],
          ["账单金额", bill],
          ["尝试次数", task.attempt_no ? `${task.attempt_no} 次` : "尚未开始"],
          [
            "最近更新",
            (!latest?.ended_at ||
              formatBeijingTime(latest.ended_at) !== formatBeijingTime(task.updated_at)) &&
              formatBeijingTime(task.updated_at),
          ],
          ["可调度时间", task.state === "QUEUED" && formatBeijingTime(task.available_at)],
        ].map(
          ([label, value]) =>
            value && (
              <div key={String(label)} className="flex min-w-0 items-baseline gap-1.5">
                <dt className="shrink-0">{label}</dt>
                <dd className="min-w-0 break-words font-medium text-ink">{value}</dd>
              </div>
            ),
        )}
      </dl>
      {task.state === "SUCCESS" && needsReconciliation(task) && (
        <TaskAdvice task={task} error={null} />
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

function AttemptRow({ attempt, compact = false }: { attempt: Attempt; compact?: boolean }) {
  const code = safeErrorCode(attempt.error_code);
  const failed = !!attempt.error_code || ["FAILED", "ABORTED", "LOST"].includes(attempt.state);
  return (
    <details className="group/attempt min-w-0">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-3 text-left transition-colors interactive-row hover:bg-surface-muted/70 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent group-open/attempt:bg-accent-soft/35 [&::-webkit-details-marker]:hidden">
        {compact ? (
          <span className="flex flex-1 items-center gap-2 py-1 text-sm font-semibold">
            <History className="size-4 text-accent" aria-hidden />
            执行记录
          </span>
        ) : (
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
            {code && (
              <span className="block break-all font-mono text-xs text-danger">错误码 {code}</span>
            )}
          </span>
        )}
        <ChevronDown
          aria-hidden
          className="size-4 shrink-0 text-muted transition-transform group-open/attempt:rotate-180"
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
        {compact && attempt.started_at && (
          <div className="col-span-full">开始 {formatBeijingTime(attempt.started_at)}</div>
        )}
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
  task,
  history,
}: {
  task: Task;
  history: ReturnType<typeof useAttempts>;
}) {
  const pagination = useCursorPagination("task.attempts.page", task.id, history);
  const attempts = cursorPageItems(history.data?.pages ?? [], pagination.page);
  const singlePage = history.isSuccess && !history.hasNextPage && history.data.pages.length === 1;
  const first = attempts[0];
  if (
    singlePage &&
    attempts.length === 1 &&
    task.state === "SUCCESS" &&
    task.attempt_no === 1 &&
    first?.attempt_no === 1 &&
    first.state === "SUCCEEDED" &&
    !first.error_code
  ) {
    return (
      <section aria-label="执行记录" className="relative min-w-0 overflow-clip">
        <RefreshLine active={history.isRefetching} />
        <AttemptRow attempt={first} compact />
      </section>
    );
  }
  return (
    <section className="relative flex min-w-0 flex-1 flex-col overflow-clip" aria-label="执行记录">
      <RefreshLine active={history.isRefetching} />
      <PanelTitle icon={History} title="执行记录" />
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

const resultTitles: Record<string, string> = {
  "live_segment.correct": "逐字稿校对结果",
  "live_segment.asr": "直播转写结果",
  "live.partial_report": "阶段报告",
  "live_segment.classify_entities": "财经实体识别结果",
  "live.partial_report.index": "报告索引结果",
  "transcript.reading_layout": "语义分段结果",
  "live.summary": "下播整场总结结果",
};

function TaskSummaryResult({
  result,
  session,
}: {
  result: NonNullable<Task["context"]>["result_detail"];
  session: string | null;
}) {
  const [manual, setManual] = useState<string | null>(null);
  if (!result) return null;
  const sections = result.sections ?? [];
  return (
    <div className="space-y-4">
      {result.title && <h3 className="text-base font-semibold leading-7">{result.title}</h3>}
      {result.brief && (
        <p className="whitespace-pre-wrap break-words text-sm leading-6 text-secondary">
          {result.brief}
        </p>
      )}
      {sections.map((section, index) => (
        <section key={`${section.heading}-${index}`} className="space-y-1">
          <h4 className="font-semibold">{section.heading}</h4>
          <p className="whitespace-pre-wrap break-words text-sm leading-6 text-secondary">
            {section.text}
          </p>
        </section>
      ))}
      <div className="flex flex-wrap items-center gap-3">
        <CopyValue showLabel label="总结正文" value={result.text} onBlocked={setManual} />
        {session && (
          <Link
            className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
            to={`/live/${session}`}
            state={{ taskSession: session, livePanel: "总结" }}
          >
            查看直播总结
            <ArrowUpRight aria-hidden className="size-3.5" />
          </Link>
        )}
      </div>
      <ManualCopy text={manual} close={() => setManual(null)} />
    </div>
  );
}

function TaskOutputs({ task }: { task: Task }) {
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
  const [showEdits, setShowEdits] = useState(false);
  const structured = !!(result?.title || result?.brief || result?.sections?.length);
  const session = visibleSession(task);
  const body = result || task.context?.result_preview;
  const empty = !body && !versions.length && !resultUrl && !summary;
  if (empty) {
    if (task.state !== "SUCCESS") return null;
    return (
      <p aria-label="实际处理结果" className="text-sm text-muted">
        暂无可展示的结果
      </p>
    );
  }
  return (
    <section
      className="surface-panel flex min-w-0 flex-1 flex-col overflow-clip"
      aria-label="实际处理结果"
    >
      <PanelTitle
        icon={PackageCheck}
        title={
          task.kind === "live.summary"
            ? result?.version_id
              ? "下播整场总结"
              : "本步产出"
            : (resultTitles[task.kind] ?? "处理结果")
        }
        summary={
          <div className="flex flex-wrap items-center justify-end gap-2 text-xs">
            {edits?.length ? (
              <Button
                variant="ghost"
                size="compact"
                aria-expanded={showEdits}
                onClick={() => setShowEdits(!showEdits)}
                className="text-accent"
              >
                {summary}
                <ChevronDown
                  aria-hidden
                  className={cn("transition-transform", showEdits && "rotate-180")}
                />
              </Button>
            ) : (
              body && summary && !structured && <Badge>{summary}</Badge>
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
      <div className="flex-1 space-y-4 p-4 text-sm empty:hidden">
        {!body && !summary && versions.length > 0 && (
          <p className="text-secondary">已登记 {versions.length} 个结果版本。</p>
        )}
        {!body && summary && <p className="break-words text-base font-medium">{summary}</p>}
        {structured && <TaskSummaryResult result={result} session={session} />}
        {result && !structured && (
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
            {showEdits && edits && edits.length > 0 && (
              <div className="border-t border-border pt-4">
                <PanelHeading as="h3" icon={FilePenLine} className="mb-2 text-sm">
                  修改明细
                </PanelHeading>
                {editPage.items.map((edit, index) => (
                  <div
                    key={`${editPage.controls.page}-${index}`}
                    className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-1.5"
                  >
                    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 break-all">
                      <del className="text-danger">{edit.original}</del>
                      <span aria-hidden="true">→</span>
                      <span className="font-medium text-success">{edit.replacement || "删除"}</span>
                    </div>
                    {edit.reason && (
                      <p className="min-w-0 break-words text-xs text-secondary">{edit.reason}</p>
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
      </div>
    </section>
  );
}

function ResultVersions({ task }: { task: Task }) {
  const versions = task.result_version_ids;
  const versionPage = usePagination(
    versions.map((id, index) => ({ id, index })),
    "task.outputs.page",
    task.id,
    10,
  );
  if (!versions.length) return null;
  return (
    <details className="group/versions">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-4 py-3 text-left transition-colors interactive-row hover:bg-surface-muted/70 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent group-open/versions:bg-accent-soft/35 [&::-webkit-details-marker]:hidden">
        <PanelHeading as="span" icon={Files}>
          结果版本（{versions.length} 个）
        </PanelHeading>
        <ChevronDown
          aria-hidden
          className="size-4 text-muted transition-transform group-open/versions:rotate-180"
        />
      </summary>
      <ul className="space-y-2 px-4 pb-3">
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
  );
}

function TaskTechnical({ task }: { task: Task }) {
  return (
    <details className="group/technical text-sm">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-4 py-3 text-left transition-colors interactive-row hover:bg-surface-muted/70 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent group-open/technical:bg-accent-soft/35 [&::-webkit-details-marker]:hidden">
        <PanelHeading as="span" icon={CodeXml}>
          技术详情
        </PanelHeading>
        <ChevronDown
          aria-hidden
          className="size-4 text-muted transition-transform group-open/technical:rotate-180"
        />
      </summary>
      <dl className="space-y-3 px-4 pb-4 text-xs text-secondary [&>div]:flex [&>div]:flex-wrap [&>div]:items-center [&>div]:justify-between [&>div]:gap-2">
        <div>
          <dt>任务类型</dt>
          <dd>{taskTitle(task.kind, task.stage)}</dd>
        </div>
        <div>
          <dt>内部类型</dt>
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
          <dt>状态码</dt>
          <dd className="font-mono">{task.state}</dd>
        </div>
      </dl>
    </details>
  );
}

const moreSections = [
  ["history", "执行记录", History],
  ["timeline", "执行时间线", ListOrdered],
  ["calls", "调用明细", ReceiptText],
  ["relations", "关联任务", GitFork],
  ["versions", "模型与版本", Layers],
  ["technical", "技术详情", CodeXml],
] as const;

type MoreSection = (typeof moreSections)[number][0];

export function TaskMoreDetailsButton() {
  return (
    <DialogTrigger asChild>
      <Button>
        <ListTree aria-hidden />
        更多详情
      </Button>
    </DialogTrigger>
  );
}

export function TaskPanels({ task }: { task: Task }) {
  const history = useAttempts(task.id);
  const latest = history.data?.pages[0]?.items.find(
    (attempt) => attempt.attempt_no === task.attempt_no,
  );
  const [moreSection, setMoreSection] = useState<MoreSection>("history");

  function moveTab(event: ReactKeyboardEvent<HTMLButtonElement>, index: number) {
    let next: number;
    if (event.key === "ArrowRight") next = (index + 1) % moreSections.length;
    else if (event.key === "ArrowLeft")
      next = (index - 1 + moreSections.length) % moreSections.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = moreSections.length - 1;
    else return;
    event.preventDefault();
    const target = moreSections[next]?.[0];
    if (!target) return;
    setMoreSection(target);
    document.getElementById("task-more-tab-" + target)?.focus();
  }

  return (
    <div className="space-y-4">
      <TaskStatus task={task} latest={latest} />
      <TaskOutputs task={task} />
      <TaskSummary task={task} latest={latest} />
      <DialogContent motion="right-sheet" className="w-[min(640px,calc(100vw-16px))]">
        <DialogHeader>
          <DialogTitle icon={ListTree}>更多详情</DialogTitle>
          <DialogDescription>按分区查看执行、调用、关联、版本与技术信息</DialogDescription>
        </DialogHeader>
        <div className="shrink-0 border-b border-border bg-surface-muted/35 px-2 py-2">
          <div
            role="tablist"
            aria-label="更多详情分区"
            className="app-scrollbar flex min-w-0 gap-1 overflow-x-auto"
          >
            {moreSections.map(([key, label, Icon], index) => {
              const active = moreSection === key;
              return (
                <button
                  key={key}
                  id={"task-more-tab-" + key}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  aria-controls={"task-more-panel-" + key}
                  tabIndex={active ? 0 : -1}
                  onClick={() => setMoreSection(key)}
                  onKeyDown={(event) => moveTab(event, index)}
                  className={cn(
                    "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent",
                    active
                      ? "bg-surface text-accent shadow-sm ring-1 ring-border"
                      : "text-secondary hover:bg-surface/70 hover:text-ink",
                  )}
                >
                  <Icon aria-hidden className="size-3.5 shrink-0" />
                  {label}
                </button>
              );
            })}
          </div>
        </div>
        <DialogBody className="p-4">
          <div
            id={"task-more-panel-" + moreSection}
            role="tabpanel"
            aria-labelledby={"task-more-tab-" + moreSection}
            className="min-w-0"
          >
            {moreSection === "history" && <ExecutionHistory history={history} task={task} />}
            {moreSection === "timeline" && (
              <TaskTraceContent
                key={task.id}
                id={task.id}
                section="timeline"
                phase={task.state + "/" + String(task.attempt_no)}
              />
            )}
            {moreSection === "calls" && <TaskTraceContent id={task.id} section="calls" />}
            {moreSection === "relations" && <TaskTraceContent id={task.id} section="relations" />}
            {moreSection === "versions" && (
              <div className="min-w-0 divide-y divide-border">
                <ResultVersions task={task} />
                <TaskTraceContent id={task.id} section="versions" />
              </div>
            )}
            {moreSection === "technical" && <TaskTechnical task={task} />}
          </div>
        </DialogBody>
      </DialogContent>
    </div>
  );
}
