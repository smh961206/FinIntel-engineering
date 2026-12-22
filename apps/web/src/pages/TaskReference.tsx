import type { MouseEvent } from "react";
import { Link } from "react-router-dom";
import { cn } from "../lib/utils";
import { taskTitle } from "./taskPresentation";

export function TaskReference({
  taskId,
  kind,
  contentTitle,
  creatorName,
  className,
  onClick,
}: {
  taskId: string | null | undefined;
  kind?: string | null;
  contentTitle?: string | null;
  creatorName?: string | null;
  className?: string;
  onClick?: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  const title = kind ? taskTitle(kind) : "任务";
  const subject = [contentTitle, creatorName].filter(Boolean).join(" · ");
  const summary = subject ? `${title} · ${subject}` : title;
  if (!taskId) {
    return <span className={cn("text-secondary", className)}>{kind ? title : "未关联任务"}</span>;
  }
  return (
    <Link
      to={"/tasks/" + taskId}
      title={[summary, taskId].join(" · ")}
      onClick={onClick}
      className={cn(
        "block min-w-0 rounded-sm hover:underline focus-visible:outline-accent",
        className,
      )}
    >
      <span className="block truncate font-medium text-accent">{title}</span>
      {subject ? (
        <span className="mt-0.5 block truncate text-xs text-secondary">{subject}</span>
      ) : null}
      <span className="mt-0.5 block truncate font-mono text-xs tabular-nums text-muted">
        #{taskId.slice(0, 8)}
      </span>
    </Link>
  );
}
