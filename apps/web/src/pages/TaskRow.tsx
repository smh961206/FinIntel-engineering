import { taskReadingLabels } from "./live/taskReading";
import { safeErrorCode, taskDisplayState, visibleSession } from "./taskGuidance";
import { taskBill, taskUsage } from "./taskBill";
import {
  AudioLines,
  Bot,
  ChevronRight,
  FileText,
  ListChecks,
  ListTree,
  ReceiptText,
} from "lucide-react";
import { Link } from "react-router-dom";
import type { Task } from "../api/tasks";
import { PlatformLogo } from "../components/PlatformLogo";
import { TaskCenterBadge } from "../components/taskStatus";
import { cn, formatBeijingTime } from "../lib/utils";
import {
  compactTaskRange,
  compactTaskSummary,
  type TaskSection,
  hasAcceptedEdits,
  isPromptReviewKind,
  liveTaskHref,
  promptReviewSourceLabel,
  registeredResultLabel,
  taskStatusInfo,
  taskCenterLabels,
  taskUpdateLabeler,
  taskAttemptLabel,
  taskKindTitle,
  taskPlatform,
  taskProgressLabel,
  taskSource,
  taskScopeLabel,
  taskDuration,
} from "./taskPresentation";

function desktopColumns(grouped: boolean) {
  return grouped
    ? "@[920px]:grid-cols-[minmax(8rem,.85fr)_minmax(0,1.8fr)_6rem_7.25rem_1rem]"
    : "@[920px]:grid-cols-[minmax(12rem,1.15fr)_minmax(0,1.8fr)_6rem_7.25rem_1rem]";
}

export function TaskColumns({ grouped = false }: { grouped?: boolean } = {}) {
  return (
    <div
      aria-hidden
      className={cn(
        "column-heading hidden gap-3 bg-surface-muted px-4 py-2.5 text-xs font-medium text-secondary @[920px]:grid @[920px]:gap-x-2.5",
        desktopColumns(grouped),
      )}
    >
      <span>{grouped ? "处理范围" : "任务"}</span>
      <span>结果</span>
      <span>最近更新</span>
      <span>状态</span>
      <span />
    </div>
  );
}

export function TaskIcon({
  kind,
  stage,
  platform: sourcePlatform,
  large = false,
  compact = false,
}: {
  kind: Task["kind"];
  stage?: string | null | undefined;
  platform?: "bilibili" | "douyin" | null | undefined;
  large?: boolean;
  compact?: boolean;
}) {
  const platform = sourcePlatform ?? taskPlatform(kind);
  if (platform) {
    return (
      <span
        className={cn(
          "grid shrink-0 place-items-center overflow-hidden rounded-full [&>svg]:size-full [&>svg]:rounded-none",
          large ? "size-13" : compact ? "size-7" : "size-9",
        )}
      >
        <PlatformLogo platform={platform} />
      </span>
    );
  }
  const type = stage || kind;
  const Icon =
    type === "live_segment.asr"
      ? AudioLines
      : type === "live.topics"
        ? ListTree
        : type === "live.summary" ||
            type.startsWith("live_segment.") ||
            type.startsWith("transcript.") ||
            type.startsWith("live.partial_report")
          ? FileText
          : type.startsWith("ai.")
            ? Bot
            : ListChecks;
  return (
    <span
      className={cn(
        "grid shrink-0 place-items-center rounded-full bg-accent-soft text-accent",
        large ? "size-13" : compact ? "size-7" : "size-9",
      )}
    >
      <Icon aria-hidden className={cn("size-5", large && "@sm:size-7")} />
    </span>
  );
}

function TaskHighlight({ task }: { task: Task }) {
  const {
    terminal,
    completed,
    failed,
    retry,
    reconcile,
    controlled,
    reason,
    title,
    historical,
    retryDelivered,
    impact,
  } = taskStatusInfo(task);
  const bill = taskBill(task);
  const duration = taskDuration(task.duration_ms);
  const usage = taskUsage(task);
  const { preview, summary: label } = taskReadingLabels(task);
  const summary = label && compactTaskSummary(label);
  const missing =
    !historical && task.missing_inputs.length
      ? "缺失输入：" + task.missing_inputs.join("、")
      : null;
  const issue = [reason, missing].filter(Boolean).join(" · ");
  const result =
    preview ||
    summary ||
    (task.result_version_ids.length
      ? registeredResultLabel(task.kind, task.result_version_ids.length)
      : task.result_resource_url
        ? isPromptReviewKind(task.kind)
          ? task.kind === "prompt.test"
            ? "已登记样本回放结果"
            : "已登记评测报告"
          : "已登记结果资源"
        : null);
  const progress =
    !historical && !completed && task.progress !== null && (!terminal || task.progress < 1);
  const running = task.state === "RUNNING" && !controlled;
  const showAttempts = task.attempt_no > 1 || (!terminal && task.attempt_no > 0);
  const secondary: string[] = [];
  let primary: string | null;
  if (historical || (reconcile && terminal)) {
    primary = title;
    if (missing) secondary.push(missing);
  } else if (controlled || retry) {
    primary = retry && !reconcile ? "最早重试 " + formatBeijingTime(task.available_at) : title;
    if (issue) secondary.push(issue);
  } else if (failed || missing) {
    primary = issue || "查看执行记录";
  } else if (terminal) {
    primary = result || reason || (task.state === "CANCELLED" ? "任务已取消" : null);
  } else if (running) {
    primary = reason || (progress ? null : "正在执行，进度未知");
  } else {
    primary = title;
    if (
      reason &&
      !["task_created", "awaiting_authorization", "success_dependencies_active"].includes(
        task.reason ?? "",
      )
    )
      secondary.push(reason);
  }
  if (retryDelivered && impact) secondary.push(impact);
  if (preview && summary && summary !== preview) secondary.push(summary);
  if (result && result !== primary) secondary.push(result);
  const subline = secondary.join(" · ");
  return (
    <>
      {primary && (
        <span
          className={cn(
            "line-clamp-2 break-words text-sm leading-5",
            terminal && !failed && !missing && "@[920px]:line-clamp-1",
            failed
              ? "font-medium text-danger"
              : (reconcile && !terminal) || missing
                ? "font-medium text-warning"
                : "text-ink",
          )}
          title={
            reason && safeErrorCode(task.reason) && reason !== task.reason
              ? [primary, task.reason].join(" · ")
              : primary
          }
        >
          {primary}
        </span>
      )}
      {(progress || showAttempts || duration || bill || subline || task.context?.simulated) && (
        <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs leading-4 text-secondary">
          {task.context?.simulated && <span className="shrink-0 text-warning">模拟结果</span>}
          {progress && (
            <span className="inline-flex shrink-0 items-center gap-2 font-semibold text-ink">
              {running && (
                <span className="h-1.5 w-20 overflow-hidden rounded-full bg-border" aria-hidden>
                  <span
                    className="block h-full rounded-full bg-accent"
                    style={{ width: taskProgressLabel(task) }}
                  />
                </span>
              )}
              {taskProgressLabel(task)}
            </span>
          )}
          {bill && (
            <span
              className={cn(
                "inline-flex min-w-0 max-w-full items-start gap-1 rounded-md border border-border/70 bg-surface-muted/45 px-1.5 py-0.5 break-words",
                task.context?.bills?.some((item) => item.unknown || item.pending) &&
                  "border-warning/30 bg-warning/10 text-warning",
              )}
              title={`费用 ${taskBill(task, "exact")} · 用量 ${taskUsage(task, "exact")}`}
            >
              <ReceiptText aria-hidden className="mt-0.5 size-3 shrink-0" />
              <span className="sr-only">费用</span>
              <span className="min-w-0 tabular-nums">{bill}</span>
            </span>
          )}
          {bill && (
            <span className="inline-flex min-w-0 max-w-full items-center rounded-md border border-border/70 bg-surface-muted/30 px-1.5 py-0.5 break-words tabular-nums">
              用量 {usage}
            </span>
          )}
          {duration && (
            <span className="tabular-nums">
              {task.attempt_no > 1 ? "最近一次耗时" : "执行耗时"} {duration}
            </span>
          )}
          {showAttempts && (
            <span className="shrink-0 text-muted">{taskAttemptLabel(task.attempt_no)}</span>
          )}
          {subline && (
            <span
              title={subline}
              className={cn(
                "min-w-0 basis-16 grow truncate",
                primary === preview && hasAcceptedEdits(task) && "text-accent",
              )}
            >
              {subline}
            </span>
          )}
        </span>
      )}
    </>
  );
}

function TaskShortId({ id }: { id: string }) {
  return (
    <span className="shrink-0 font-mono text-xs tabular-nums text-muted" title={id}>
      #{id.slice(0, 8)}
    </span>
  );
}

function TaskScope({ task }: { task: Task }) {
  const scope = taskScopeLabel(task);
  if (!scope) return null;
  // 分章页数与来源都属于核验结果，窄列允许换行，不截掉后半段。
  if (task.kind === "live.summary")
    return (
      <span className="break-words text-xs leading-5 tabular-nums text-secondary">{scope}</span>
    );
  const boundary = scope.lastIndexOf(" · ");
  const range = boundary >= 0 ? compactTaskRange(scope.slice(boundary + 3)) : null;
  return (
    <span className="min-w-0 tabular-nums text-xs leading-5 text-secondary" title={scope}>
      {range ? (
        <span className="block break-words @[920px]:truncate">
          {scope.slice(0, boundary)} · <span className="inline-block max-w-full">{range}</span>
        </span>
      ) : boundary >= 0 ? (
        <>
          <span className="block truncate">{scope.slice(0, boundary)}</span>
          <span className="block text-muted">{range}</span>
        </>
      ) : (
        <span className="block truncate">{scope}</span>
      )}
    </span>
  );
}

function TaskRow({
  liveSessionId,
  task,
  grouped,
  showKind,
  updateLabel,
}: {
  liveSessionId: string;
  task: Task;
  grouped: boolean;
  showKind: boolean;
  updateLabel: (full: string) => string;
}) {
  const fullTime = formatBeijingTime(task.updated_at, "exact");
  const title = taskKindTitle(task);
  const source = taskSource(task);
  const context = task.context;
  const review = isPromptReviewKind(task.kind);
  const reviewSource = review
    ? promptReviewSourceLabel(task.kind, context?.content_title, context?.creator_name)
    : null;
  const subject = review
    ? title
    : context?.content_title || (task.content_id ? "关联内容名称未获取" : "未关联内容");
  const sourceLabel = reviewSource ?? source;
  const secondary = review ? reviewSource : [title, source].filter(Boolean).join(" · ");
  return (
    <Link
      data-task-id={task.id}
      to={
        liveSessionId && !review && visibleSession(task) === liveSessionId
          ? liveTaskHref(task.id, liveSessionId)
          : "/tasks/" + task.id
      }
      title={[title, review ? reviewSource : subject, review ? null : source, task.id]
        .filter(Boolean)
        .join(" · ")}
      className={cn(
        "group grid grid-cols-[minmax(0,1fr)_auto_1rem] items-center gap-x-3 gap-y-2 px-4 py-3 text-sm @max-[25rem]:items-start @max-[25rem]:gap-x-1.5 @max-[25rem]:px-3 @max-[25rem]:py-2 transition-colors interactive-row focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent @[920px]:gap-x-2.5",
        grouped &&
          "@[600px]:@max-[920px]:grid-cols-[minmax(8rem,.9fr)_minmax(0,1fr)_auto_1rem] @[600px]:@max-[920px]:gap-y-1",
        desktopColumns(grouped),
      )}
    >
      <span className="col-start-1 row-start-1 flex min-w-0 items-center gap-3">
        {!grouped && <TaskIcon kind={task.kind} stage={task.stage} platform={context?.platform} />}
        {grouped ? (
          <span className="grid min-w-0 gap-1">
            <span className="sr-only">
              {subject} {sourceLabel}
            </span>
            <span className={showKind ? "flex min-w-0 items-baseline gap-2" : "sr-only"}>
              <span className="truncate font-medium" title={title}>
                {title}
              </span>
              {showKind && <TaskShortId id={task.id} />}
            </span>
            {context?.scope && (
              <>
                <span className="sr-only">处理范围</span>
                <TaskScope task={task} />
              </>
            )}
            {!showKind && <TaskShortId id={task.id} />}
          </span>
        ) : (
          <span className="grid min-w-0 gap-1">
            <span className="flex min-w-0 items-baseline gap-2">
              <span className="truncate font-semibold group-hover:text-accent" title={subject}>
                {subject}
              </span>
              <TaskShortId id={task.id} />
            </span>
            <span
              className="truncate text-xs text-secondary"
              title={
                review
                  ? (secondary ?? undefined)
                  : [title === task.kind ? title : `${title} · ${task.kind}`, source]
                      .filter(Boolean)
                      .join(" · ")
              }
            >
              {secondary}
            </span>
            {context?.scope && <TaskScope task={task} />}
          </span>
        )}
      </span>
      <span
        className={cn(
          "col-span-full row-start-2 grid min-w-0 gap-1 tabular-nums @[920px]:col-auto @[920px]:row-start-1",
          grouped &&
            "@[600px]:@max-[920px]:col-start-2 @[600px]:@max-[920px]:col-end-3 @[600px]:@max-[920px]:row-start-1 @[600px]:@max-[920px]:row-end-3",
        )}
      >
        <span className="sr-only">结果</span>
        <TaskHighlight task={task} />
      </span>
      <span
        className={cn(
          "col-span-full row-start-3 min-w-0 text-xs tabular-nums text-secondary @[920px]:col-auto @[920px]:row-start-1",
          grouped &&
            "@[600px]:@max-[920px]:col-start-3 @[600px]:@max-[920px]:col-end-4 @[600px]:@max-[920px]:row-start-2 @[600px]:@max-[920px]:text-right",
        )}
      >
        <span className={cn("mr-2 text-muted @[920px]:sr-only", grouped && "@[600px]:sr-only")}>
          最近更新
        </span>
        <time dateTime={task.updated_at} title={fullTime}>
          {updateLabel(fullTime)}
        </time>
      </span>
      <span
        className={cn(
          "col-start-2 row-start-1 flex min-w-0 items-center justify-end @[920px]:col-auto @[920px]:justify-start",
          grouped && "@[600px]:@max-[920px]:col-start-3",
        )}
      >
        <TaskCenterBadge task={task} />
      </span>
      <ChevronRight
        aria-hidden
        className={cn(
          "col-start-3 row-start-1 size-4 text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-accent @[920px]:col-auto",
          grouped && "@[600px]:@max-[920px]:col-start-4",
        )}
      />
    </Link>
  );
}

function TaskGroupHeader({
  first,
  tasks,
  expanded,
  toggle,
}: {
  first: Task;
  tasks: Task[];
  expanded: boolean;
  toggle: () => void;
}) {
  const counts = new Map<keyof typeof taskCenterLabels, number>();
  for (const task of tasks) {
    const state = taskDisplayState(task);
    counts.set(state, (counts.get(state) ?? 0) + 1);
  }
  const changed = tasks.filter(hasAcceptedEdits).length;
  const review = isPromptReviewKind(first.kind);
  const subject = review
    ? taskKindTitle(first)
    : first.context?.content_title || "关联内容名称未获取";
  const source = review
    ? promptReviewSourceLabel(first.kind, first.context?.content_title, first.context?.creator_name)
    : taskSource(first);
  const stages = new Set(tasks.map((task) => task.stage ?? task.kind));
  const mixed = stages.size > 1;
  const kindLabel = review ? null : mixed ? `${stages.size} 类任务` : taskKindTitle(first);
  return (
    <button
      type="button"
      aria-expanded={expanded}
      onClick={toggle}
      className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 bg-surface-muted/65 px-4 py-2.5 @max-[34rem]:gap-x-2 @max-[34rem]:px-3 text-left text-sm hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent"
    >
      <ChevronRight
        aria-hidden
        className={cn(
          "size-4 shrink-0 text-secondary transition-transform",
          expanded && "rotate-90",
        )}
      />
      <TaskIcon kind={first.kind} stage={first.stage} platform={first.context?.platform} compact />
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-3 gap-y-0.5 @[700px]:flex-nowrap @[700px]:items-center">
        <span className="truncate font-semibold @max-[700px]:basis-full" title={subject}>
          {subject}
        </span>
        {kindLabel && (
          <span
            className="truncate text-secondary @max-[700px]:text-xs"
            title={mixed ? undefined : first.kind}
          >
            {kindLabel}
          </span>
        )}
        {source && (
          <span
            className={cn("truncate text-xs", review ? "text-secondary" : "text-muted")}
            title={source}
          >
            {source}
          </span>
        )}
      </span>
      <span className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums text-secondary @[700px]:w-auto @[700px]:max-w-[42%] @[700px]:justify-end @[700px]:pl-0">
        <span>本页 {tasks.length} 条</span>
        {changed > 0 && <span className="text-accent">有修改 {changed} 条</span>}
        {Array.from(counts, ([state, count]) => (
          <span
            key={state}
            className={cn(
              "whitespace-nowrap",
              expanded &&
                (state === "SUCCESS" ||
                  state === "CANCELLED" ||
                  state === "RUNNING" ||
                  state === "RETRY_WAITING") &&
                "@max-[700px]:sr-only",
              state === "SUCCESS" && "text-success",
              (state === "FAILED" || state === "UNDELIVERED") && "text-danger",
              (state === "PARTIAL_SUCCESS" ||
                state === "RECONCILE" ||
                state === "DELIVERY_PENDING" ||
                state === "BILLING_PENDING" ||
                state === "OTHER_PENDING") &&
                "text-warning",
              state === "RUNNING" && "text-accent",
            )}
          >
            {taskCenterLabels[state]} {count}
          </span>
        ))}
      </span>
    </button>
  );
}

export function TaskRows({
  liveSessionId,
  sections,
  collapsed,
  toggle,
}: {
  liveSessionId: string;
  sections: TaskSection[];
  collapsed: string[];
  toggle: (ids: string[], collapse: boolean) => void;
}) {
  const updateLabel = taskUpdateLabeler(new Date());
  return sections.map(({ items, id }) => {
    const first = items[0];
    if (!first) return null;
    const grouped = id !== null;
    const expanded = !grouped || !collapsed.includes(id);
    const mixed =
      grouped && items.some((task) => (task.stage ?? task.kind) !== (first.stage ?? first.kind));
    return (
      <div key={first.id} className="divide-y divide-border">
        {grouped && (
          <TaskGroupHeader
            first={first}
            tasks={items}
            expanded={expanded}
            toggle={() => toggle([id], expanded)}
          />
        )}
        {expanded && (
          <>
            <TaskColumns grouped={grouped} />
            {items.map((task) => (
              <TaskRow
                key={task.id}
                liveSessionId={liveSessionId}
                task={task}
                grouped={grouped}
                showKind={mixed}
                updateLabel={updateLabel}
              />
            ))}
          </>
        )}
      </div>
    );
  });
}
