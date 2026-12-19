import { Bot, ChevronRight, ListChecks } from "lucide-react";
import { Link } from "react-router-dom";
import type { Task } from "../api/tasks";
import { PlatformLogo } from "../components/PlatformLogo";
import { TaskStatusBadge, terminalTaskStates } from "../components/taskStatus";
import { cn, formatBeijingTime } from "../lib/utils";
import { taskAttemptLabel, taskPlatform, taskProgressLabel, taskTitle } from "./taskPresentation";

const desktopColumns =
  "@[920px]:grid-cols-[minmax(15rem,1.65fr)_7rem_minmax(9.75rem,auto)_6rem_1rem]";

export function TaskColumns() {
  return (
    <div
      aria-hidden
      className={cn(
        "hidden gap-3 border-t border-border bg-surface-muted/45 px-5 py-2.5 text-xs font-medium text-secondary @[920px]:grid",
        desktopColumns,
      )}
    >
      <span>任务</span>
      <span>执行情况</span>
      <span>最近更新</span>
      <span>状态</span>
      <span />
    </div>
  );
}

export function TaskIcon({ kind, large = false }: { kind: Task["kind"]; large?: boolean }) {
  const platform = taskPlatform(kind);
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
  const Icon = kind.startsWith("ai.") ? Bot : ListChecks;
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

export function TaskRow({ task }: { task: Task }) {
  const control = terminalTaskStates.includes(task.state) ? "none" : task.control;
  const title = taskTitle(task.kind);
  return (
    <Link
      to={"/tasks/" + task.id}
      className={cn(
        "group grid grid-cols-[minmax(0,1fr)_auto_1rem] items-center gap-x-3 gap-y-2 p-4 text-sm transition-colors hover:bg-surface-muted/65 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent sm:px-5 @[920px]:gap-x-3 @[920px]:py-3.5",
        desktopColumns,
      )}
    >
      <span className="col-start-1 row-start-1 flex min-w-0 items-center gap-3">
        <TaskIcon kind={task.kind} />
        <span className="grid min-w-0 gap-1">
          <span className="truncate font-semibold group-hover:text-accent" title={task.kind}>
            {title}
          </span>
          <span className="flex min-w-0 items-center gap-1.5 truncate font-mono text-[11px] text-muted">
            {title !== task.kind && (
              <>
                <span className="truncate" title={task.kind}>
                  {task.kind}
                </span>
                <span aria-hidden>·</span>
              </>
            )}
            <span title={task.id}>#{task.id.slice(0, 8)}</span>
          </span>
        </span>
      </span>
      <span className="col-span-3 col-start-1 row-start-2 flex flex-wrap items-baseline gap-x-2 pl-12 tabular-nums @[920px]:col-span-1 @[920px]:col-start-2 @[920px]:row-start-1 @[920px]:grid @[920px]:gap-1 @[920px]:pl-0">
        <span className="font-medium text-ink">{taskProgressLabel(task)}</span>
        <span className="text-xs text-muted">{taskAttemptLabel(task.attempt_no)}</span>
      </span>
      <span className="col-span-3 col-start-1 row-start-3 pl-12 text-xs tabular-nums text-secondary @[920px]:col-span-1 @[920px]:col-start-3 @[920px]:row-start-1 @[920px]:pl-0">
        <span className="mr-2 text-muted @[920px]:sr-only">最近更新</span>
        <time dateTime={task.updated_at} title="最近更新">
          {formatBeijingTime(task.updated_at)}
        </time>
      </span>
      <span className="col-start-2 row-start-1 flex flex-col items-end gap-1 @[920px]:col-start-4 @[920px]:items-start">
        <TaskStatusBadge state={task.state} control={control} />
      </span>
      <ChevronRight
        aria-hidden
        className="col-start-3 row-start-1 size-4 text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-accent @[920px]:col-start-5"
      />
    </Link>
  );
}
