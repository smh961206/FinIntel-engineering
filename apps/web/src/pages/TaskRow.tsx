import { Bot, ChevronRight, ListChecks } from "lucide-react";
import { Link } from "react-router-dom";
import type { Task } from "../api/tasks";
import { PlatformLogo } from "../components/PlatformLogo";
import { TaskStatusBadge, terminalTaskStates } from "../components/taskStatus";
import { cn, formatBeijingTime } from "../lib/utils";
import { controlLabels, taskPlatform, taskTitle } from "./taskPresentation";

const columns = "@[880px]:grid-cols-[minmax(12rem,2fr)_minmax(7rem,1fr)_5rem_9rem_6rem_1rem]";

export function TaskColumns() {
  return (
    <div
      aria-hidden
      className={cn(
        "hidden gap-3 border-t border-border bg-surface-muted/60 px-5 py-3 text-xs font-medium text-secondary @[880px]:grid",
        columns,
      )}
    >
      <span>任务类型 / ID</span>
      <span>任务进度</span>
      <span>尝试次数</span>
      <span>更新时间</span>
      <span>任务状态</span>
    </div>
  );
}

export function TaskIcon({ kind, large = false }: { kind: Task["kind"]; large?: boolean }) {
  const platform = taskPlatform(kind);
  if (platform) {
    const logo = <PlatformLogo platform={platform} />;
    return large ? (
      <span className="grid size-13 shrink-0 place-items-center overflow-hidden rounded-full [&>svg]:size-full [&>svg]:rounded-none">
        {logo}
      </span>
    ) : (
      logo
    );
  }
  const Icon = kind.startsWith("ai.") ? Bot : ListChecks;
  return (
    <span
      className={cn(
        "grid shrink-0 place-items-center bg-accent-soft text-accent",
        large ? "size-13 rounded-full" : "size-9 rounded-lg",
      )}
    >
      <Icon aria-hidden className={cn("size-5", large && "@sm:size-7")} />
    </span>
  );
}

export function TaskRow({ task }: { task: Task }) {
  const control = terminalTaskStates.includes(task.state) ? "none" : task.control;
  const progress = task.progress === null ? null : Math.round(task.progress * 100);
  return (
    <Link
      to={"/tasks/" + task.id}
      className={cn(
        "group grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-2 p-4 text-sm transition-colors hover:bg-surface-muted/70 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent sm:px-5",
        columns,
      )}
    >
      <span className="flex min-w-0 items-center gap-3">
        <TaskIcon kind={task.kind} />
        <span className="grid min-w-0 gap-1">
          <span className="truncate font-semibold group-hover:text-accent" title={task.kind}>
            {taskTitle(task.kind)}
          </span>
          <span title={task.id} className="truncate font-mono text-xs text-muted">
            {task.id}
          </span>
        </span>
      </span>
      <span className="col-span-full flex items-center gap-2 text-xs tabular-nums text-secondary @[880px]:col-auto @max-[880px]:pl-12">
        <span className="sr-only">任务进度</span>
        {progress === null && task.state === "RUNNING" ? (
          <>
            <span aria-hidden className="fi-track h-1.5 flex-1" />
            进度未知
          </>
        ) : progress === null ? (
          "暂无进度"
        ) : (
          <>
            <span
              aria-hidden
              className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-surface-muted"
            >
              <span
                className={cn(
                  "block h-full rounded-full",
                  task.state === "SUCCESS"
                    ? "bg-success"
                    : task.state === "FAILED"
                      ? "bg-danger"
                      : "bg-accent",
                )}
                style={{ width: String(progress) + "%" }}
              />
            </span>
            <span className="w-9 text-right">{progress}%</span>
          </>
        )}
      </span>
      <span className="col-span-full flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums text-secondary @[880px]:contents @max-[880px]:pl-12">
        <span className="@[880px]:pl-3">
          <span className="@[880px]:sr-only">尝试 </span>
          <span className="tabular-nums">{task.attempt_no}</span> 次
        </span>
        <time className="text-muted" dateTime={task.updated_at}>
          {formatBeijingTime(task.updated_at)}
        </time>
      </span>
      <span className="col-start-2 row-start-1 flex flex-col items-end gap-1 @[880px]:col-auto @[880px]:row-auto @[880px]:items-start">
        <TaskStatusBadge state={task.state} />
        {control !== "none" && (
          <span className="text-xs text-warning">{controlLabels[control]}</span>
        )}
      </span>
      <ChevronRight
        aria-hidden
        className="col-start-3 row-start-1 size-4 text-muted group-hover:text-accent @[880px]:col-auto @[880px]:row-auto"
      />
    </Link>
  );
}
