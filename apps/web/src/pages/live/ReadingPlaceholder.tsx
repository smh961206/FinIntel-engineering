import type { ApiSchemas } from "../../api/client";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Spinner } from "../../components/ui/skeleton";
import { sessionTasksHref } from "./sessionTasks";
import { stageCurrentStatus } from "./stageStatus";
import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

export function PlaceholderArt({
  icon: Icon,
  animated = false,
}: {
  icon: LucideIcon;
  animated?: boolean;
}) {
  return (
    <div
      aria-hidden
      data-reading-placeholder
      className="relative mb-4 grid size-12 shrink-0 place-items-center rounded-full bg-accent-soft text-accent"
    >
      <Icon className="size-5" strokeWidth={1.7} />
      {animated && (
        <Spinner className="absolute size-14 [animation-duration:1.5s] [stroke-width:0.9] motion-reduce:hidden" />
      )}
    </div>
  );
}

export function ReadingPlaceholder({
  icon,
  title,
  description,
  stage,
  sessionId,
  children,
}: {
  icon: LucideIcon;
  title: string;
  description?: string;
  stage?: ApiSchemas["LiveStageHealth"] | undefined;
  sessionId?: string;
  children?: ReactNode;
}) {
  const status = stage ? stageCurrentStatus(stage) : null;
  return (
    <div className="flex min-h-full flex-col items-center justify-center gap-3 px-4 py-6 text-center">
      <div
        role={status?.tone === "danger" ? "alert" : "status"}
        className="flex flex-col items-center"
      >
        <PlaceholderArt icon={icon} animated={!!stage?.running} />
        {status && <StatusBadge tone={status.tone}>{status.badge}</StatusBadge>}
        <h3 className="mt-2 text-sm font-semibold leading-6 text-ink">
          {status && stage?.state !== "SUCCESS" ? status.text : title}
        </h3>
        {description && (
          <p className="mt-1 max-w-md text-sm leading-6 text-secondary">{description}</p>
        )}
      </div>
      <div className="flex flex-wrap items-center justify-center gap-2 empty:hidden">
        {children}
        {stage && sessionId && (
          <Button asChild size="compact" variant={children ? "secondary" : "primary"}>
            <Link to={sessionTasksHref(sessionId, { kind: stage.kind })}>查看任务</Link>
          </Button>
        )}
      </div>
    </div>
  );
}
