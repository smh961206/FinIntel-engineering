import { AudioLines, Bot, ChevronRight, FileText, ListChecks, ListTree } from "lucide-react";
import { useTabState } from "../stores/tabState";
import { Link } from "react-router-dom";
import type { Task } from "../api/tasks";
import { PlatformLogo } from "../components/PlatformLogo";
import { TaskStatusBadge, taskStateLabels, terminalTaskStates } from "../components/taskStatus";
import { cn, formatBeijingTime } from "../lib/utils";
import {
  compactTaskRange,
  compactTaskSummary,
  groupPageTasks,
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
        "column-heading hidden gap-3 bg-surface-muted px-5 py-2.5 text-xs font-medium text-secondary @[920px]:grid @[920px]:gap-x-2.5",
        desktopColumns(grouped),
      )}
    >
      <span>{grouped ? "任务编号" : "任务"}</span>
      {!grouped && <span>关联内容</span>}
      <span>处理范围</span>
      <span>实际结果 / 进度</span>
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
  const control = terminalTaskStates.includes(task.state) ? "none" : task.control;
  const title = taskTitle(task.kind);
  const source = taskSource(task);
  const context = task.context;
  const terminal = terminalTaskStates.includes(task.state);
  const showProgress = !terminal || (task.progress !== null && task.progress < 1);
  const subject = context?.content_title || (task.content_id ? "关联内容名称未获取" : "未关联内容");
  return (
    <Link
      to={"/tasks/" + task.id}
      title={grouped ? [title, subject, source].filter(Boolean).join(" · ") : undefined}
      className={cn(
        "group grid grid-cols-[minmax(0,1fr)_auto_1rem] items-center gap-x-3 gap-y-2 px-4 py-3 text-sm transition-colors hover:bg-surface-muted/65 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent sm:px-5 @[920px]:gap-x-2.5",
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
        {context?.result_preview && (
          <span
            className="line-clamp-2 break-words text-sm leading-5 text-ink @[920px]:line-clamp-1"
            title={context.result_preview}
          >
            {context.result_preview}
          </span>
        )}
        {context?.result_summary && (
          <span
            className={cn(
              "line-clamp-2 break-words text-xs text-muted",
              context.result_preview && "@[920px]:line-clamp-1",
              /^采纳 [1-9]\d* 处校对修改$/.test(context.result_summary) && "text-accent",
            )}
            title={context.result_summary}
          >
            {compactTaskSummary(context.result_summary)}
          </span>
        )}
        {showProgress && (
          <span className="flex min-w-0 flex-wrap items-baseline gap-x-1.5">
            <span className="font-medium text-ink">{taskProgressLabel(task)}</span>
            {!terminal && task.attempt_no > 0 && (
              <span className="text-xs text-muted">{taskAttemptLabel(task.attempt_no)}</span>
            )}
          </span>
        )}
        {context?.simulated === true && <span className="text-xs text-muted">模拟结果</span>}
        {terminal && !context?.result_preview && !context?.result_summary && (
          <span className="text-xs text-secondary">
            {task.result_version_ids.length > 0
              ? `${task.result_version_ids.length} 个已登记结果版本`
              : task.result_resource_url
                ? "已登记结果资源"
                : "暂无已登记结果"}
          </span>
        )}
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
        <TaskStatusBadge state={task.state} control={control} />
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
  const subject = first.context?.content_title || "关联内容名称未获取";
  const source = taskSource(first);
  return (
    <button
      type="button"
      aria-expanded={expanded}
      onClick={toggle}
      className="flex w-full flex-wrap items-center gap-x-3 gap-y-2 bg-surface-muted/65 px-4 py-3 text-left text-sm hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent sm:px-5"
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

export function TaskRows({ tasks, grouped }: { tasks: Task[]; grouped: boolean }) {
  const [collapsed, setCollapsed] = useTabState<string[]>("tasks.collapsed", []);
  const groups = grouped ? groupPageTasks(tasks) : tasks.map((task) => [task]);
  const updateLabel = taskUpdateLabeler(new Date());
  // 相邻单行任务共用表头。每段单独限定吸顶范围，避免跨组显示错误的列名。
  const sections: { items: Task[]; grouped: boolean }[] = [];
  for (const items of groups) {
    const previous = sections.at(-1);
    if (items.length === 1 && previous && !previous.grouped) previous.items.push(...items);
    else sections.push({ items: [...items], grouped: items.length > 1 });
  }
  return sections.map(({ items, grouped }) => {
    const first = items[0];
    if (!first) return null;
    const id = JSON.stringify([
      first.kind,
      first.content_id,
      first.context?.live_session_id,
      first.context?.platform,
    ]);
    const expanded = !collapsed.includes(id);
    return (
      <div key={first.id} className="divide-y divide-border">
        {grouped && (
          <TaskGroupHeader
            first={first}
            tasks={items}
            expanded={expanded}
            toggle={() =>
              setCollapsed((previous) =>
                expanded ? [...previous.slice(-99), id] : previous.filter((key) => key !== id),
              )
            }
          />
        )}
        {(!grouped || expanded) && (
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
