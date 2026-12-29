import type { MouseEvent } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import { useTaskHref } from "./billingNavigation";
import { isPromptReviewKind, promptReviewSourceLabel, taskTitle } from "./taskPresentation";

export function TaskReturn({ taskId }: { taskId: string | null }) {
  const href = useTaskHref(taskId, true);
  return href ? (
    <Button asChild size="compact">
      <Link to={href}>
        <ArrowLeft aria-hidden />
        返回任务详情
      </Link>
    </Button>
  ) : null;
}

export function TaskReference({
  taskId,
  kind,
  stage,
  contentTitle,
  creatorName,
  className,
  onClick,
  state,
}: {
  taskId: string | null | undefined;
  kind?: string | null;
  stage?: string | null | undefined;
  contentTitle?: string | null;
  creatorName?: string | null;
  className?: string;
  state?: unknown;
  onClick?: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  const kindLabel = kind ? taskTitle(kind, stage) : "任务";
  const content = contentTitle?.trim();
  const review = isPromptReviewKind(kind);
  const heading = review ? kindLabel : content || kindLabel;
  const detail = review
    ? promptReviewSourceLabel(kind ?? "prompt.test", content, creatorName)
    : [content ? kindLabel : null, creatorName?.trim()].filter(Boolean).join(" · ");
  const summary = [heading, detail].filter(Boolean).join(" · ");
  const href = useTaskHref(taskId, false);
  if (!taskId || !href) {
    return (
      <span className={cn("text-secondary", className)}>{kind ? kindLabel : "未关联任务"}</span>
    );
  }
  return (
    <Link
      to={href}
      title={[summary, taskId].join(" · ")}
      state={state}
      onClick={onClick}
      className={cn(
        "block min-w-0 rounded-sm hover:underline focus-visible:outline-accent",
        className,
      )}
    >
      <span className="block truncate font-medium text-accent">{heading}</span>
      {detail && <span className="mt-0.5 block truncate text-xs text-secondary">{detail}</span>}
      <span className="mt-0.5 block truncate font-mono text-xs tabular-nums text-muted">
        #{taskId.slice(0, 8)}
      </span>
    </Link>
  );
}
