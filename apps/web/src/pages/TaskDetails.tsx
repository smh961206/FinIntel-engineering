import { TaskIssueHistory, TaskSuccessor } from "./TaskIssueHistory";
import { TaskExceptionReview } from "./TaskExceptionReview";
import { taskReadingDetail, taskReadingLabels } from "./live/taskReading";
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
import {
  needsReconciliation,
  safeErrorCode,
  taskDisplayState,
  taskGuidance,
  visibleSession,
} from "./taskGuidance";
import { focusTaskDetail } from "./useCallLookup";
import { TaskSliceTrace } from "./TaskSliceTrace";
import { canTraceSlice } from "./taskSliceNavigation";
import { TaskTraceContent } from "./TaskTrace";
import { TaskReviewResult } from "./TaskReviewResult";
import { taskBill, taskUsage } from "./taskBill";
import { Link } from "react-router-dom";
import { TaskResultText } from "./TaskResultText";
import { Pagination } from "../components/Pagination";
import { cursorPageItems, useCursorPagination, usePagination } from "../lib/usePagination";
import { ReadFailure } from "../components/ReadFailure";
import { PanelHeading, PanelTitle } from "../components/PanelHeader";
import { useInfiniteQuery } from "@tanstack/react-query";
import {
  Activity,
  FilePenLine,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  ExternalLink,
  History,
  GitFork,
  ReceiptText,
  ListTree,
  Maximize2,
  Minimize2,
  ArrowUpRight,
  PackageCheck,
} from "lucide-react";
import { type ReactNode, useId, useRef, useState } from "react";
import { queryKeys } from "../api/queryKeys";
import { listAttempts, type Attempt, type Task } from "../api/tasks";
import { RowSkeletons } from "../components/Loading";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { RefreshLine } from "../components/ui/skeleton";
import { Badge, StatusBadge } from "../components/ui/badge";
import { cn, formatBeijingTime } from "../lib/utils";
import {
  compactTaskSummary,
  hasStructuredSummaryResult,
  isAuxiliaryTaskKind,
  isPromptReplayKind,
  isPromptReviewKind,
  registeredResultLabel,
  safeResultUrl,
  taskPlatform,
  taskProgressLabel,
  taskTitle,
  historyAvailable,
  successorFor,
  taskStatusInfo,
  taskDuration,
} from "./taskPresentation";
import { offset } from "./live/playbackTime";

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
  return taskDuration(attempt.duration_ms);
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
      ? `/settings/billing?task=${task.id}`
      : destination === "外部服务"
        ? "/settings/providers"
        : destination === "提示词工程"
          ? "/prompts"
          : destination === "直播详情" && session
            ? "/live/" + session
            : null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2 @sm:pt-3">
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
  const {
    terminal,
    failed,
    retry,
    reconcile,
    reason,
    controlled,
    title,
    completed,
    partialCoverage,
    historical,
    impact,
  } = taskStatusInfo(task, error);
  const successor = successorFor(task, error);
  const missing = !historical && task.missing_inputs.length > 0;
  const waiting = task.state.startsWith("WAITING_") || retry || missing || reconcile;
  const percent = task.progress === null ? null : Math.round(task.progress * 100);
  const showProgress =
    !historical && !completed && percent !== null && (!terminal || percent < 100);
  const working = task.state === "RUNNING" && !controlled;
  if (!partialCoverage && (completed || (task.state === "SUCCESS" && needsReconciliation(task))))
    return null;
  return (
    <section
      aria-label="任务状态"
      role={failed ? "alert" : undefined}
      className={cn(
        "surface-panel space-y-2 p-3 text-sm @sm:space-y-3 @sm:p-4",
        failed
          ? "border-danger/25 bg-danger/5"
          : waiting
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
      {task.context?.review_tag && <TaskExceptionReview key={task.id} task={task} />}
      {historical && impact && <p className="text-secondary">{impact}</p>}
      {successor && <TaskSuccessor successor={successor} />}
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
        {partialCoverage && (
          <div className="space-y-1.5">
            <p>以下缺口来自生成结果时使用的源材料。</p>
            {task.outcome?.coverage_gaps.length ? (
              <ul className="space-y-1 text-xs text-secondary">
                {task.outcome.coverage_gaps.map((gap, index) => (
                  <li key={`${gap.reason}-${gap.start_ms}-${index}`} className="tabular-nums">
                    {gap.reason}：{offset(gap.start_ms, true)}～
                    {gap.end_ms === null ? "尚未恢复" : offset(gap.end_ms, true)}
                  </li>
                ))}
              </ul>
            ) : (
              <p>冻结输入记录了部分覆盖，但没有可展示的具体缺口范围。</p>
            )}
          </div>
        )}
        {reason && <p className="font-medium text-ink">{reason}</p>}
        {missing && <p>缺失输入：{task.missing_inputs.join("、")}</p>}
        {!historical && !completed && error && error !== reason && (
          <p className="text-xs wrap-anywhere text-muted">
            {latest?.state === "ABORTED" ? "中止原因" : "最近一次错误码"}：{error}
          </p>
        )}
        {retry && !reconcile && (
          <p className="font-medium tabular-nums text-ink">
            最早重试时间：{formatBeijingTime(task.available_at)}
          </p>
        )}
        {failed && !reason && !error && !missing && !reconcile && <p>请查看执行记录。</p>}
      </div>
      {!completed && !(task.state === "SUCCESS" && needsReconciliation(task)) && (
        <TaskAdvice task={task} error={error} />
      )}
    </section>
  );
}

const detailSections = ["执行过程", "调用信息", "关联任务"] as const;
type DetailTitle = (typeof detailSections)[number];
type SummaryTarget = Exclude<DetailTitle, "关联任务">;

// 首次加载的骨架和末区可能不够高，无法把目标滚到顶端。标题仍可见时保留显式定位。
function visibleDetail(body: HTMLElement, prefix: string): DetailTitle {
  const top = body.getBoundingClientRect().top;
  if (body.scrollTop <= 0) return "执行过程";
  const bottom = body.scrollHeight - body.clientHeight - body.scrollTop <= 1;
  let current: DetailTitle = "执行过程";
  for (const title of detailSections) {
    const section = document.getElementById(prefix + title);
    if (!section) continue;
    const offset = section.getBoundingClientRect().top - top;
    if (section === document.activeElement && offset >= 0 && offset < body.clientHeight)
      return title;
    if (offset <= 20) current = title;
  }
  return bottom ? "关联任务" : current;
}

function TaskSummary({
  task,
  latest,
  onDetails,
}: ExecutionProps & { onDetails: (target: SummaryTarget, trigger: HTMLButtonElement) => void }) {
  const { retryDelivered, impact } = taskStatusInfo(task, safeErrorCode(latest?.error_code));
  const elapsed = latest && duration(latest);
  const bill = taskBill(task);
  return (
    <section className="min-w-0 space-y-2 px-1" aria-label="执行概况">
      <dl className="flex flex-wrap items-baseline gap-x-5 gap-y-1 text-xs leading-5 tabular-nums text-secondary">
        {[
          [task.attempt_no > 1 ? "最近一次耗时" : "执行耗时", elapsed],
          ["费用", bill],
          ["用量", taskUsage(task)],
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
              <div key={String(label)} className="flex min-w-0 max-w-full items-baseline gap-2">
                <dt className="shrink-0">{label}</dt>
                <dd className="min-w-0 font-medium wrap-anywhere text-ink">
                  {label === "费用" ? (
                    <Button
                      size="compact"
                      variant="ghost"
                      className="h-auto max-w-full gap-1 px-0 py-0 text-left text-accent pointer-coarse:min-h-11"
                      aria-haspopup="dialog"
                      aria-label={`查看调用信息，费用 ${value}`}
                      onClick={(e) => onDetails("调用信息", e.currentTarget)}
                    >
                      <span className="min-w-0 wrap-anywhere">{value}</span>
                      <ChevronRight aria-hidden className="shrink-0" />
                    </Button>
                  ) : (
                    value
                  )}
                </dd>
              </div>
            ),
        )}
      </dl>
      {historyAvailable(task) && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-secondary">
          {retryDelivered && <span className="font-medium text-success">{impact}</span>}
          {task.context?.issue_history && (
            <span>异常尝试 {task.context.issue_history.failure_count} 次</span>
          )}
          <Button
            variant="ghost"
            size="compact"
            aria-haspopup="dialog"
            className="text-accent"
            onClick={(e) => onDetails("执行过程", e.currentTarget)}
          >
            <History aria-hidden />
            查看异常记录
          </Button>
        </div>
      )}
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

function AttemptRow({ attempt }: { attempt: Attempt }) {
  const code = safeErrorCode(attempt.error_code);
  const failed = attempt.state === "FAILED" || attempt.state === "LOST";
  const started = attempt.started_at ? formatBeijingTime(attempt.started_at) : null;
  const ended = attempt.ended_at ? formatBeijingTime(attempt.ended_at) : null;
  const sameDay = !!started && !!ended && started.slice(0, 10) === ended.slice(0, 10);
  const timeRange =
    started && ended
      ? `${sameDay ? started.slice(11) : started} → ${sameDay ? ended.slice(11) : ended}`
      : started
        ? `开始 ${started}`
        : ended
          ? `结束 ${ended}`
          : null;
  return (
    <li className="min-w-0 py-3">
      <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
        <span>第 {attempt.attempt_no} 次尝试</span>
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
      </div>
      <p className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary tabular-nums">
        {timeRange && (
          <time
            dateTime={attempt.started_at ?? attempt.ended_at ?? undefined}
            title={[started && `开始 ${started}`, ended && `结束 ${ended}`]
              .filter(Boolean)
              .join("　")}
          >
            {timeRange}
          </time>
        )}
        {duration(attempt) && <span>耗时 {duration(attempt)}</span>}
      </p>
      {code && (
        <p
          className={cn(
            "mt-1.5 break-all font-mono text-xs",
            failed ? "text-danger" : "text-secondary",
          )}
        >
          {attempt.state === "ABORTED" ? "中止原因" : "错误码"} {code}
        </p>
      )}
      <dl className="mt-2 flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-secondary">
        <div className="flex min-w-0 items-baseline gap-1">
          <dt>执行 ID</dt>
          <dd className="min-w-0">
            <CopyableReference label="执行 ID" value={attempt.id} />
          </dd>
        </div>
        <div className="flex items-baseline gap-1">
          <dt>状态码</dt>
          <dd className="font-mono text-ink">{attempt.state}</dd>
        </div>
      </dl>
    </li>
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
  const [expanded, setExpanded] = useState(false);
  const attemptId = useId();
  const pagination = useCursorPagination("task.attempts.page", task.id, history);
  const attempts = cursorPageItems(history.data?.pages ?? [], pagination.page);
  const singlePage = history.isSuccess && !history.hasNextPage && history.data.pages.length === 1;
  const first = attempts[0];
  if (
    singlePage &&
    attempts.length === 1 &&
    taskDisplayState(task) === "SUCCESS" &&
    !task.context?.issue_history &&
    task.attempt_no === 1 &&
    first?.attempt_no === 1 &&
    first.state === "SUCCEEDED" &&
    !first.error_code
  ) {
    return (
      <section aria-label="执行记录" className="relative min-w-0 overflow-clip">
        <RefreshLine active={history.isRefetching} />
        <Button
          size="compact"
          variant="ghost"
          className="my-1 px-1 text-secondary pointer-coarse:min-h-11"
          aria-expanded={expanded}
          aria-controls={attemptId}
          onClick={() => setExpanded(!expanded)}
        >
          <ChevronRight aria-hidden className={cn(expanded && "rotate-90")} />
          {expanded ? "隐藏执行记录" : "执行成功 · 查看执行记录"}
        </Button>
        <ul id={attemptId} hidden={!expanded}>
          {expanded && <AttemptRow attempt={first} />}
        </ul>
      </section>
    );
  }
  return (
    <section className="relative flex min-w-0 flex-1 flex-col overflow-clip" aria-label="执行记录">
      <RefreshLine active={history.isRefetching} />
      {history.isPending ? (
        <RowSkeletons label="正在读取执行记录" layout="history" />
      ) : (
        <>
          {history.isError && !history.isFetchNextPageError && (
            <div className="py-2">
              <ReadFailure
                name="执行记录"
                stale={history.isRefetchError}
                message="执行记录加载失败"
                retrying={history.isFetching}
                retry={() => void history.refetch()}
              />
            </div>
          )}
          <ul className="divide-y divide-border">
            {attempts.map((attempt) => (
              <AttemptRow attempt={attempt} key={attempt.id} />
            ))}
          </ul>
          <Pagination sticky flush {...pagination.controls} />
        </>
      )}
    </section>
  );
}

const resultTitles: Record<string, string> = {
  "live_segment.correct": "逐字稿校对结果",
  "live_segment.asr": "直播转写结果",
  "live.partial_report": "阶段报告",
  "live_segment.classify_entities": "财经实体识别",
  "live.partial_report.index": "报告索引",
  "transcript.reading_layout": "语义分段结果",
  "live.topics": "实时主题时间轴结果",
  "live.summary": "下播整场总结结果",
};

// 旧分章的“原文摘录”摘要取自第一行前 75 字。只在正文确实以它开头时去重。
function summaryReading(
  kind: string,
  original: NonNullable<NonNullable<Task["context"]>["result_detail"]>,
) {
  const reading = taskReadingDetail(kind, original);
  const first = reading.sections?.[0];
  const excerpt = reading.brief?.match(/^原文摘录[：:]\s*(.+)$/u)?.[1]?.trim();
  if (
    kind !== "live.summary" ||
    reading.version_id != null ||
    reading.title !== "逐字稿摘录" ||
    first?.heading !== "逐字稿原文" ||
    !excerpt ||
    !first.text.trimStart().startsWith(excerpt)
  )
    return reading;
  const parts = (reading.sections ?? []).map(({ heading, text }) => [heading, text].join("\n"));
  return { ...reading, brief: null, text: [reading.title, ...parts].join("\n\n") };
}

function TaskSummaryResult({
  kind,
  original,
}: {
  kind: string;
  original: NonNullable<Task["context"]>["result_detail"];
}) {
  const [manual, setManual] = useState<string | null>(null);
  const [raw, setRaw] = useState(false);
  if (!original) return null;
  const reading = summaryReading(kind, original);
  const result = raw ? original : reading;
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
        {reading !== original && (
          <Button size="compact" variant="ghost" onClick={() => setRaw(!raw)}>
            {raw ? "返回阅读版" : "查看原始结果"}
          </Button>
        )}
      </div>
      <ManualCopy text={manual} close={() => setManual(null)} />
    </div>
  );
}

const entityKindLabels: Record<string, string> = {
  index: "指数",
  industry: "行业",
  company: "公司",
  stock: "股票",
  fund: "基金",
  person: "人物",
};

function TaskAuxiliaryResult({
  task,
  result,
}: {
  task: Task;
  result: NonNullable<NonNullable<Task["context"]>["result_detail"]>;
}) {
  if (task.kind === "live_segment.classify_entities") {
    const entities = result.sections ?? [];
    return (
      <div className="space-y-3">
        <p className="font-medium text-ink">{result.brief ?? `${entities.length} 个实体提及`}</p>
        <ul aria-label="实体提及结果" className="divide-y divide-border">
          {entities.map((entity, index) => (
            <li
              key={`${entity.heading}-${index}`}
              className="flex flex-wrap items-center gap-2 py-2 first:pt-0 last:pb-0"
            >
              <span className="font-medium text-ink">{entity.heading}</span>
              <Badge>{entityKindLabels[entity.text] ?? entity.text}</Badge>
              <span className="text-secondary">提及</span>
            </li>
          ))}
        </ul>
      </div>
    );
  }
  if (task.kind === "live.partial_report") {
    return (
      <div className="space-y-3">
        <p role="note" className="rounded-control bg-warning/10 px-3 py-2 text-warning">
          阶段报告、非最终总结
        </p>
        <p>
          <span className="mr-2 font-medium text-ink">覆盖情况</span>
          <span className="text-secondary">{result.brief ?? "覆盖范围未知"}</span>
        </p>
        <TaskResultText result={result} label="阶段报告正文" />
      </div>
    );
  }
  if (task.kind === "live.partial_report.index") {
    return (
      <div className="space-y-3">
        <p className="font-medium text-ink">{result.brief}</p>
        {(result.sections ?? []).map((section, index) => (
          <p key={`${section.heading}-${index}`} className="text-secondary">
            <span className="mr-2 font-medium text-ink">{section.heading}</span>
            {section.text}
          </p>
        ))}
      </div>
    );
  }
  return null;
}

function TaskOutputs({ task }: { task: Task }) {
  const resultUrl = safeResultUrl(task.result_resource_url);
  const versions = task.result_version_ids;
  const result = task.context?.result_detail;
  const reviewResult = task.context?.review_detail;
  const edits = result?.edits;
  const correction = task.kind === "live_segment.correct";
  const legacy = correction && task.context?.correction_source === "legacy";
  const review = isPromptReviewKind(task.kind);
  const replay = isPromptReplayKind(task.kind);
  const auxiliary = isAuxiliaryTaskKind(task.kind);
  const unchanged = result && result.source_text === result.text;
  const { preview, summary: label } = taskReadingLabels(task);
  const summary = edits?.length
    ? `已采纳 ${edits.length} 处修改`
    : unchanged && !legacy
      ? "未发生修改"
      : label
        ? compactTaskSummary(label)
        : null;
  const editPage = usePagination(edits ?? [], "task.edits.page", task.id, 10);
  const [showEdits, setShowEdits] = useState(false);
  const structured = !auxiliary && hasStructuredSummaryResult(result);
  const body = result || preview || reviewResult;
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
          review
            ? replay
              ? "样本回放结果"
              : "评测结果"
            : task.kind === "live.summary"
              ? result?.version_id
                ? "下播整场总结"
                : "本步产出"
              : (resultTitles[task.kind] ?? "处理结果")
        }
        summary={
          <div className="flex flex-wrap items-center justify-end gap-2 text-xs">
            {auxiliary && <Badge>辅助任务 · 仅供追溯</Badge>}
            {task.context?.simulated && <Badge className="text-warning">模拟结果</Badge>}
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
              body &&
              summary &&
              !reviewResult &&
              !structured &&
              !auxiliary && <Badge>{summary}</Badge>
            )}
            {!review && resultUrl && (
              <a
                href={resultUrl}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-xs text-accent hover:underline"
              >
                打开结果资源
                <ExternalLink aria-hidden className="size-3.5" />
              </a>
            )}
          </div>
        }
      />
      <div className="flex-1 space-y-4 p-4 text-sm empty:hidden">
        {reviewResult ? (
          <TaskReviewResult
            review={reviewResult}
            completed={taskDisplayState(task) === "SUCCESS"}
          />
        ) : auxiliary && result ? (
          <TaskAuxiliaryResult task={task} result={result} />
        ) : (
          <>
            {!body && !summary && versions.length > 0 && (
              <p className="text-secondary">
                {registeredResultLabel(task.kind, versions.length)}。
              </p>
            )}
            {!body && summary && <p className="break-words text-base font-medium">{summary}</p>}
            {structured && <TaskSummaryResult key={task.id} kind={task.kind} original={result} />}
            {result && !structured && (
              <div className="space-y-4">
                <TaskResultText
                  key={
                    (result.version_id ?? "") + "/" + (result.correction_versions?.source_id ?? "")
                  }
                  result={result}
                  label={
                    legacy
                      ? "保留的逐字稿原文"
                      : correction
                        ? "校对后逐字稿"
                        : task.kind === "live_segment.asr"
                          ? "原始转写"
                          : task.kind === "live.partial_report"
                            ? "阶段报告正文"
                            : "结果正文"
                  }
                />
                {showEdits && edits && edits.length > 0 && (
                  <div className="border-t border-border pt-4">
                    <PanelHeading as="h3" icon={FilePenLine} className="mb-2 text-sm">
                      修改明细
                    </PanelHeading>
                    {edits.some((edit) => edit.start == null) && (
                      <p className="mb-2 text-xs text-secondary">
                        历史记录未核实修改位置，以下理由仅对应所列词对。
                      </p>
                    )}
                    {editPage.items.map((edit, index) => (
                      <div
                        key={`${editPage.controls.page}-${index}`}
                        className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-1.5"
                      >
                        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 break-all">
                          <del className="text-danger">{edit.original}</del>
                          <span aria-hidden="true">→</span>
                          <span className="font-medium text-success">
                            {edit.replacement || "删除"}
                          </span>
                        </div>
                        {edit.reason && (
                          <p className="min-w-0 break-words text-xs text-secondary">
                            {edit.reason}
                          </p>
                        )}
                      </div>
                    ))}
                    <Pagination sticky {...editPage.controls} />
                  </div>
                )}
              </div>
            )}
            {!result && preview && (
              <p className="whitespace-pre-wrap break-words text-sm leading-6">{preview}</p>
            )}
            {review && !body && !summary && versions.length === 0 && (
              <p className="text-secondary">
                {task.state === "SUCCESS" || task.state === "PARTIAL_SUCCESS"
                  ? replay
                    ? "本次样本回放未登记可展示的检查报告。"
                    : "本次评测未返回可展示的报告。"
                  : replay
                    ? "回放完成后将在这里显示结果。"
                    : "评测完成后将在这里显示基线与候选的对比结果。"}
              </p>
            )}
          </>
        )}
      </div>
    </section>
  );
}

function DetailSection({
  id,
  icon: Icon,
  title,
  children,
}: {
  id: string;
  icon: typeof History;
  title: string;
  children: ReactNode;
}) {
  return (
    <section
      id={id}
      tabIndex={-1}
      aria-label={title}
      className="min-w-0 scroll-mt-4 space-y-2 border-t border-border py-4 first:border-t-0 focus-visible:outline-2 focus-visible:outline-accent"
    >
      <PanelHeading as="h3" icon={Icon}>
        {title}
      </PanelHeading>
      <div className="min-w-0">{children}</div>
    </section>
  );
}

function DetailGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0">
      <h4 className="sr-only">{title}</h4>
      <div className="min-w-0">{children}</div>
    </section>
  );
}

export function TaskMoreDetailsButton() {
  return (
    <DialogTrigger asChild>
      <Button
        size="compact"
        title="查看执行过程、调用信息和关联任务"
        aria-description="查看执行过程、调用信息和关联任务"
      >
        <ListTree aria-hidden />
        更多详情
      </Button>
    </DialogTrigger>
  );
}

function SliceSection({ task, initial }: { task: Task; initial: boolean }) {
  const [expanded, setExpanded] = useState(initial);
  const id = useId();
  return (
    <div className="mb-3 border-b border-border pb-2">
      <Button
        size="compact"
        variant="ghost"
        aria-expanded={expanded}
        aria-controls={id}
        onClick={() => setExpanded(!expanded)}
        className="mb-1 text-accent"
      >
        <ChevronDown className={expanded ? "rotate-180" : ""} aria-hidden />
        同片追溯
      </Button>
      <div id={id}>{expanded && <TaskSliceTrace task={task} />}</div>
    </div>
  );
}

export function TaskPanels({
  task,
  requestedCall,
  openSlice,
  restoreSliceFocus,
  openDetails,
}: {
  task: Task;
  requestedCall?: string | null;
  openSlice: boolean;
  restoreSliceFocus: () => void;
  openDetails: () => void;
}) {
  const shortcut = useRef<{ target: SummaryTarget; trigger: HTMLButtonElement } | null>(null);
  const openedFromSlice = useRef(false);
  const prefix = useId();
  const [wide, setWide] = useState(false);
  const [current, setCurrent] = useState<DetailTitle>("执行过程");
  const WidthIcon = wide ? Minimize2 : Maximize2;
  const history = useAttempts(task.id);
  const latest = history.data?.pages[0]?.items.find(
    (attempt) => attempt.attempt_no === task.attempt_no,
  );
  return (
    <div className="space-y-4">
      <TaskStatus task={task} latest={latest} />
      <TaskOutputs task={task} />
      <TaskSummary
        task={task}
        latest={latest}
        onDetails={(target, trigger) => {
          shortcut.current = { target, trigger };
          openDetails();
        }}
      />
      <DialogContent
        motion="right-sheet"
        className={cn("max-sm:w-full", wide && "sm:w-[min(840px,calc(100vw-16px))]")}
        onOpenAutoFocus={(event) => {
          openedFromSlice.current = openSlice && canTraceSlice(task);
          if (shortcut.current) {
            event.preventDefault();
            focusTaskDetail(document.getElementById(prefix + shortcut.current.target));
          } else if (openedFromSlice.current) {
            event.preventDefault();
            focusTaskDetail(document.getElementById(prefix + "关联任务"));
          }
        }}
        onCloseAutoFocus={(event) => {
          setWide(false);
          setCurrent("执行过程");
          if (shortcut.current) {
            if (shortcut.current.trigger.isConnected) {
              event.preventDefault();
              shortcut.current.trigger.focus();
            }
            shortcut.current = null;
          } else if (openedFromSlice.current) {
            event.preventDefault();
            restoreSliceFocus();
          }
        }}
      >
        <DialogHeader className="pt-3 pr-5 pb-2">
          <div className="flex min-h-8 items-center justify-between pr-7">
            <DialogTitle icon={ListTree}>更多详情</DialogTitle>
            <Button
              size="iconCompact"
              variant="ghost"
              aria-label={wide ? "恢复默认宽度" : "加宽详情"}
              title={wide ? "恢复默认宽度" : "加宽详情"}
              className="hidden sm:inline-flex pointer-coarse:size-11"
              onClick={() => setWide(!wide)}
            >
              <WidthIcon aria-hidden />
            </Button>
          </div>
          <DialogDescription>
            {taskTitle(task.kind, task.stage)} ·{" "}
            {task.attempt_no ? `第 ${task.attempt_no} 次尝试` : "尚未开始"}
          </DialogDescription>
          <nav
            aria-label="详情内定位"
            className="mt-2 grid grid-cols-3 gap-0.5 rounded-control bg-surface-muted p-0.5"
          >
            {detailSections.map((title) => {
              const target = prefix + title;
              return (
                <Button
                  key={title}
                  size="compact"
                  variant="ghost"
                  className={cn(
                    "min-w-0 px-0 hover:bg-surface hover:text-accent pointer-coarse:h-11",
                    current === title && "border-border bg-surface text-accent shadow-sm",
                  )}
                  aria-current={current === title ? "location" : undefined}
                  aria-label={"定位到" + title}
                  aria-controls={target}
                  onClick={() => focusTaskDetail(document.getElementById(target))}
                >
                  {title}
                </Button>
              );
            })}
          </nav>
        </DialogHeader>
        <DialogBody
          className="space-y-0 py-0"
          onFocusCapture={({ target }) => {
            const section = detailSections.find((title) =>
              document.getElementById(prefix + title)?.contains(target),
            );
            if (section) setCurrent(section);
          }}
          onScroll={({ currentTarget }) => setCurrent(visibleDetail(currentTarget, prefix))}
        >
          <DetailSection id={prefix + "执行过程"} icon={History} title="执行过程">
            <TaskIssueHistory task={task} error={safeErrorCode(latest?.error_code)} />
            <ExecutionHistory history={history} task={task} />
            <DetailGroup title="执行步骤">
              <TaskTraceContent
                key={task.id}
                id={task.id}
                section="timeline"
                task={task}
                taskKind={task.kind}
                phase={task.state + "/" + String(task.attempt_no)}
              />
            </DetailGroup>
          </DetailSection>
          <DetailSection id={prefix + "调用信息"} icon={ReceiptText} title="调用信息">
            <DetailGroup title="调用明细">
              <TaskTraceContent
                id={task.id}
                section="calls"
                requestedCall={requestedCall}
                bill={taskBill(task)}
                usage={taskUsage(task)}
                task={task}
              />
            </DetailGroup>
            <DetailGroup title="模型与版本">
              <div className="min-w-0 divide-y divide-border">
                <TaskTraceContent id={task.id} section="versions" taskKind={task.kind} />
              </div>
            </DetailGroup>
          </DetailSection>
          <DetailSection id={prefix + "关联任务"} icon={GitFork} title="关联任务">
            {canTraceSlice(task) && <SliceSection task={task} initial={openSlice} />}
            <TaskTraceContent id={task.id} section="relations" taskKind={task.kind} />
          </DetailSection>
        </DialogBody>
      </DialogContent>
    </div>
  );
}
