import { AudioLines, Bot, ChevronRight, FileText, ListChecks, ListTree } from "lucide-react";
import { Link } from "react-router-dom";
import type { Task } from "../api/tasks";
import { PlatformLogo } from "../components/PlatformLogo";
import { TaskStatusBadge, terminalTaskStates } from "../components/taskStatus";
import { cn, formatBeijingTime } from "../lib/utils";
import {
  taskAttemptLabel,
  taskPlatform,
  taskProgressLabel,
  taskSource,
  taskTitle,
} from "./taskPresentation";

const desktopColumns =
  "@[1024px]:grid-cols-[minmax(10rem,1fr)_minmax(8.5rem,.85fr)_minmax(8rem,.9fr)_minmax(13rem,2fr)_8.5rem_7.75rem_1rem]";

export function TaskColumns() {
  return (
    <div
      aria-hidden
      className={cn(
        "hidden gap-3 border-t border-border bg-surface-muted/45 px-5 py-2.5 text-xs font-medium text-secondary @[1024px]:grid @[1024px]:gap-x-2.5",
        desktopColumns,
      )}
    >
      <span>任务</span>
      <span>关联内容</span>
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
}: {
  kind: Task["kind"];
  platform?: "bilibili" | "douyin" | null | undefined;
  large?: boolean;
}) {
  const platform = sourcePlatform ?? taskPlatform(kind);
  if (platform) {
    return (
      <span
        className={cn(
          "grid shrink-0 place-items-center overflow-hidden rounded-full [&>svg]:size-full [&>svg]:rounded-none",
          large ? "size-13" : "size-9",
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
        large ? "size-13" : "size-9",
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
        "grid min-w-0 grid-cols-[3.5rem_minmax(0,1fr)] items-baseline gap-x-2 gap-y-1 @[600px]:grid-cols-1 @[1024px]:block",
        className,
      )}
    >
      <span className="text-xs text-muted @[1024px]:sr-only">{label}</span>
      <span
        className="line-clamp-2 min-w-0 break-words text-xs leading-5 text-secondary"
        title={value}
      >
        {boundary >= 0 ? (
          <>
            <span className="block truncate">{value.slice(0, boundary)}</span>
            <span className="block truncate">{value.slice(boundary + 3)}</span>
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

export function TaskRow({ task, repeated = false }: { task: Task; repeated?: boolean }) {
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
      title={repeated ? [title, subject, source].filter(Boolean).join(" · ") : undefined}
      className={cn(
        "group grid grid-cols-[2.25rem_minmax(0,1fr)_auto_1rem] items-center gap-x-3 gap-y-2 px-4 py-3 text-sm transition-colors hover:bg-surface-muted/65 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent sm:px-5 @[1024px]:gap-x-2.5",
        desktopColumns,
      )}
    >
      <span className="col-span-2 col-start-1 row-start-1 flex min-w-0 items-center gap-3 @[1024px]:col-span-1">
        {!repeated && <TaskIcon kind={task.kind} platform={context?.platform} />}
        <span className="grid min-w-0 gap-1">
          <span
            className={repeated ? "sr-only" : "truncate font-semibold group-hover:text-accent"}
            title={title === task.kind ? title : `${title} · ${task.kind}`}
          >
            {title}
          </span>
          <span className="truncate font-mono text-[11px] text-muted" title={task.id}>
            #{task.id.slice(0, 8)}
          </span>
        </span>
      </span>
      <span className="col-span-3 col-start-2 row-start-2 grid min-w-0 gap-2 @[600px]:grid-cols-2 @[1024px]:contents">
        {repeated ? (
          <span className="sr-only">
            {subject} {source}
          </span>
        ) : (
          <TaskField
            label="关联内容"
            value={subject}
            secondary={source}
            className="@[1024px]:col-start-2 @[1024px]:row-start-1"
          />
        )}
        <TaskField
          label="处理范围"
          value={context?.scope || "—"}
          split
          className="tabular-nums @[1024px]:col-start-3 @[1024px]:row-start-1"
        />
      </span>
      <span className="col-span-3 col-start-2 row-start-3 flex min-w-0 flex-wrap items-baseline gap-x-2 tabular-nums @[1024px]:col-span-1 @[1024px]:col-start-4 @[1024px]:row-start-1 @[1024px]:grid @[1024px]:gap-1">
        {context?.result_preview && (
          <span
            className="line-clamp-2 break-words text-sm leading-5 text-ink"
            title={context.result_preview}
          >
            {context.result_preview}
          </span>
        )}
        {context?.result_summary && (
          <span
            className="line-clamp-2 break-words text-xs text-secondary"
            title={context.result_summary}
          >
            {context.result_summary === "采纳 0 处校对修改"
              ? "本次未采纳校对修改"
              : context.result_summary}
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
      <span className="col-span-3 col-start-2 row-start-4 min-w-0 text-xs tabular-nums text-secondary @[1024px]:col-span-1 @[1024px]:col-start-5 @[1024px]:row-start-1">
        <span className="mr-2 text-muted @[1024px]:sr-only">最近更新</span>
        <time dateTime={task.updated_at} title="最近更新">
          {formatBeijingTime(task.updated_at)}
        </time>
      </span>
      <span className="col-start-3 row-start-1 flex min-w-0 items-center justify-end @[1024px]:col-start-6 @[1024px]:justify-start">
        <TaskStatusBadge state={task.state} control={control} />
      </span>
      <ChevronRight
        aria-hidden
        className="col-start-4 row-start-1 size-4 text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-accent @[1024px]:col-start-7"
      />
    </Link>
  );
}
