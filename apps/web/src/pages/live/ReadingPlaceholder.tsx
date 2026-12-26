import type { ApiSchemas } from "../../api/client";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { sessionTasksHref } from "./sessionTasks";
import { stageCurrentStatus } from "./stageStatus";
import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "../../lib/utils";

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
      className="relative my-5 grid h-14 w-24 place-items-center text-accent"
    >
      <span className="absolute inset-x-5 inset-y-1 -rotate-12 rounded-xl bg-accent/10" />
      <span className="relative grid size-11 place-items-center rounded-lg bg-accent-soft">
        <Icon className="size-6" strokeWidth={1.6} />
      </span>
      <span
        className={cn(
          "absolute top-1 right-1 size-1.5 rounded-full bg-accent/30",
          animated && "motion-safe:animate-pulse",
        )}
      />
      <span
        className={cn(
          "absolute bottom-2 left-1 size-1 rounded-full bg-accent/40",
          animated && "motion-safe:animate-pulse [animation-delay:300ms]",
        )}
      />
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
            <a href={sessionTasksHref(sessionId, { kind: stage.kind })}>查看任务</a>
          </Button>
        )}
      </div>
    </div>
  );
}
