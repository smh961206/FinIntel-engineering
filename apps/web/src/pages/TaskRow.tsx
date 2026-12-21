import { safeErrorCode } from "./taskGuidance";
import { taskBill } from "./taskBill";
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
import { TaskStatusBadge, taskStateLabels } from "../components/taskStatus";
import { cn, formatBeijingTime } from "../lib/utils";
import {
  compactTaskRange,
  compactTaskSummary,
  type TaskSection,
  hasAcceptedEdits,
  taskStatusInfo,
  taskUpdateLabeler,
  taskAttemptLabel,
  taskPlatform,
  taskProgressLabel,
  taskSource,
  taskTitle,
} from "./taskPresentation";

function desktopColumns(grouped: boolean) {
  return grouped
    ? "@[920px]:grid-cols-[7rem_11rem_minmax(0,1fr)_6rem_7.75rem_1rem]"
    : "@[920px]:grid-cols-[minmax(10rem,1fr)_minmax(8rem,.9fr)_10rem_minmax(0,1.75fr)_6rem_7.75rem_1rem]";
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
      <span>{grouped ? "任务编号" : "任务"}</span>
      {!grouped && <span>关联内容</span>}
      <span>处理范围</span>
      <span>处理结果 / 执行情况</span>
      <span>最近更新</span>
      <span>状态</span>
      <span />
    </div>
  );
}

export function TaskIcon({
  kind,
  platform: sourcePlatform,
  large = false,
  compact = false,
}: {
  kind: Task["kind"];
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
  const Icon =
    kind === "live_segment.asr"
      ? AudioLines
      : kind === "timeline.delta"
        ? ListTree
        : kind.startsWith("live_segment.") ||
            kind.startsWith("transcript.") ||
            kind.startsWith("live.partial_report")
          ? FileText
          : kind.startsWith("ai.")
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

function TaskField({
  label,
  value,
  className,
  secondary,
  split = false,
}: {
  label: string;
  value: string;
  className: string;
  secondary?: string;
  split?: boolean;
}) {
  const boundary = split ? value.lastIndexOf(" · ") : -1;
  return (
    <span
      className={cn(
        "grid min-w-0 grid-cols-[3.5rem_minmax(0,1fr)] items-baseline gap-x-2 gap-y-1 @[600px]:grid-cols-1 @[920px]:block",
        className,
      )}
    >
      <span className="text-xs text-muted @[920px]:sr-only">{label}</span>
      <span className="min-w-0 break-words text-xs leading-5 text-secondary" title={value}>
        {boundary >= 0 ? (
          <>
            <span className="block truncate">{value.slice(0, boundary)}</span>
            <span className="block text-muted">{compactTaskRange(value.slice(boundary + 3))}</span>
          </>
        ) : (
          <>
            <span className="block truncate" title={value}>
              {value}
            </span>
            {secondary && (
              <span className="block truncate text-muted" title={secondary}>
                {secondary}
              </span>
            )}
          </>
        )}
      </span>
    </span>
  );
}

function TaskHighlight({ task }: { task: Task }) {
  const { terminal, failed, retry, reconcile, controlled, reason, title } = taskStatusInfo(task);
  const bill = taskBill(task);
  const preview = task.context?.result_preview;
  const summary = task.context?.result_summary && compactTaskSummary(task.context.result_summary);
  const missing = task.missing_inputs.length ? "缺失输入：" + task.missing_inputs.join("、") : null;
  const issue = [reason, missing].filter(Boolean).join(" · ");
  const result =
    preview ||
    summary ||
    (task.result_version_ids.length
      ? `${task.result_version_ids.length} 个已登记结果版本`
      : task.result_resource_url
        ? "已登记结果资源"
        : null);
  const progress = task.progress !== null && (!terminal || task.progress < 1);
  const running = task.state === "RUNNING" && !controlled;
  const showAttempts = task.attempt_no > 1 || (!terminal && task.attempt_no > 0);
  const secondary: string[] = [];
  let primary: string | null;
  if (controlled || retry) {
    primary = retry && !reconcile ? "最早重试 " + formatBeijingTime(task.available_at) : title;
    if (issue) secondary.push(issue);
  } else if (failed || missing) {
    primary = issue || "未记录具体原因，查看执行记录";
  } else if (terminal) {
    primary = result || reason || (task.state === "CANCELLED" ? "任务已取消" : "未登记结果");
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
                : task.state === "SUCCESS" && !result && !reason
                  ? "text-xs text-muted"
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
      {(progress || showAttempts || bill || subline || task.context?.simulated) && (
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
                "inline-flex min-w-0 items-start gap-1 break-words",
                task.context?.bills?.some((item) => item.unknown || item.pending) && "text-warning",
              )}
              title={"账单金额 · " + bill}
            >
              <ReceiptText aria-hidden className="mt-px size-3.5 shrink-0" />
              <span className="sr-only">账单金额</span>
              <span className="min-w-0">{bill}</span>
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

function TaskRow({
  task,
  grouped,
  updateLabel,
}: {
  task: Task;
  grouped: boolean;
  updateLabel: (full: string) => string;
}) {
  const fullTime = formatBeijingTime(task.updated_at);
  const title = taskTitle(task.kind);
  const source = taskSource(task);
  const context = task.context;

  const subject = context?.content_title || (task.content_id ? "关联内容名称未获取" : "未关联内容");
  return (
    <Link
      to={"/tasks/" + task.id}
      title={grouped ? [title, subject, source].filter(Boolean).join(" · ") : undefined}
      className={cn(
        "group grid grid-cols-[minmax(0,1fr)_auto_1rem] items-center gap-x-3 gap-y-2 px-4 py-3 text-sm transition-colors interactive-row focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent @[920px]:gap-x-2.5",
        grouped &&
          "@[600px]:@max-[920px]:grid-cols-[10rem_minmax(0,1fr)_auto_1rem] @[600px]:@max-[920px]:gap-y-1",
        desktopColumns(grouped),
      )}
    >
      <span className="col-start-1 row-start-1 flex min-w-0 items-center gap-3">
        {!grouped && <TaskIcon kind={task.kind} platform={context?.platform} />}
        <span className="grid min-w-0 gap-1">
          <span
            className={grouped ? "sr-only" : "truncate font-semibold group-hover:text-accent"}
            title={title === task.kind ? title : `${title} · ${task.kind}`}
          >
            {title}
          </span>
          <span className="truncate font-mono text-xs text-muted" title={task.id}>
            #{task.id.slice(0, 8)}
          </span>
        </span>
      </span>
      <span
        className={cn(
          "col-span-full row-start-2 grid min-w-0 gap-2 @[920px]:contents",
          grouped ? "@[600px]:@max-[920px]:col-span-1" : "@[600px]:grid-cols-2",
        )}
      >
        {grouped ? (
          <span className="sr-only">
            {subject} {source}
          </span>
        ) : (
          <TaskField
            label="关联内容"
            value={subject}
            secondary={source}
            className="@[920px]:row-start-1"
          />
        )}
        <TaskField
          label="处理范围"
          value={context?.scope || "—"}
          split
          className="tabular-nums @[920px]:row-start-1"
        />
      </span>
      <span
        className={cn(
          "col-span-full row-start-3 grid min-w-0 gap-1 tabular-nums @[920px]:col-auto @[920px]:row-start-1",
          grouped &&
            "@[600px]:@max-[920px]:col-start-2 @[600px]:@max-[920px]:col-end-3 @[600px]:@max-[920px]:row-start-1 @[600px]:@max-[920px]:row-end-3",
        )}
      >
        <TaskHighlight task={task} />
      </span>
      <span
        className={cn(
          "col-span-full row-start-4 min-w-0 text-xs tabular-nums text-secondary @[920px]:col-auto @[920px]:row-start-1",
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
        <TaskStatusBadge state={task.state} control={task.control} />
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
  const counts = new Map<Task["state"], number>();
  for (const { state } of tasks) counts.set(state, (counts.get(state) ?? 0) + 1);
  const changed = tasks.filter(hasAcceptedEdits).length;
  const subject = first.context?.content_title || "关联内容名称未获取";
  const source = taskSource(first);
  return (
    <button
      type="button"
      aria-expanded={expanded}
      onClick={toggle}
      className="flex w-full flex-wrap items-center gap-x-3 gap-y-2 bg-surface-muted/65 px-4 py-3 text-left text-sm hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent"
    >
      <ChevronRight
        aria-hidden
        className={cn(
          "size-4 shrink-0 text-secondary transition-transform",
          expanded && "rotate-90",
        )}
      />
      <TaskIcon kind={first.kind} platform={first.context?.platform} compact />
      <span className="flex min-w-0 flex-1 flex-col gap-x-3 gap-y-1 @[700px]:flex-row @[700px]:items-center">
        <span className="truncate font-semibold" title={first.kind}>
          {taskTitle(first.kind)}
        </span>
        <span className="truncate text-secondary" title={subject}>
          {subject}
        </span>
        {source && (
          <span className="truncate text-xs text-muted" title={source}>
            {source}
          </span>
        )}
      </span>
      <span className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 pl-7 text-xs tabular-nums text-secondary @[700px]:w-auto @[700px]:max-w-[42%] @[700px]:justify-end @[700px]:pl-0">
        <span>本页 {tasks.length} 条</span>
        {changed > 0 && <span className="text-accent">有修改 {changed} 条</span>}
        {Array.from(counts, ([state, count]) => (
          <span
            key={state}
            className={cn(
              "whitespace-nowrap",
              state === "SUCCESS" && "text-success",
              (state === "FAILED" || state === "PARTIAL_SUCCESS") && "text-danger",
              state === "RUNNING" && "text-accent",
            )}
          >
            {taskStateLabels[state]} {count}
          </span>
        ))}
      </span>
    </button>
  );
}

export function TaskRows({
  sections,
  collapsed,
  toggle,
}: {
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
              <TaskRow key={task.id} task={task} grouped={grouped} updateLabel={updateLabel} />
            ))}
          </>
        )}
      </div>
    );
  });
}
