import {
  CircleAlert,
  CircleCheck,
  CircleMinus,
  CircleX,
  Clock3,
  FileText,
  LoaderCircle,
  RotateCcw,
} from "lucide-react";
import { Link } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { LiveHint } from "./LiveHint";
import { listStatus, type ReadingStatus } from "./readingStatus";
import { sessionTasksHref } from "./sessionTasks";

const tones = {
  accent: "text-accent",
  neutral: "text-muted",
  success: "text-success",
  danger: "text-danger",
  warning: "text-warning",
};

const icons = {
  accent: Clock3,
  neutral: CircleMinus,
  success: CircleCheck,
  danger: CircleX,
  warning: CircleAlert,
};

function Mark({ status }: { status: ReadingStatus }) {
  const Icon = status.spinning
    ? LoaderCircle
    : status.recovered
      ? RotateCcw
      : status.label === "有报告"
        ? FileText
        : icons[status.tone];
  return (
    <Icon
      aria-hidden
      strokeWidth={2}
      className={cn(
        "size-3.5! shrink-0",
        tones[status.tone],
        status.spinning && "motion-safe:animate-spin",
      )}
    />
  );
}

export function ReadingStages({ session }: { session: ApiSchemas["LiveSession"] }) {
  const statuses = (["逐字稿", "时间轴", "总结"] as const).map((name) => ({
    name,
    ...listStatus(session, name),
  }));
  return (
    <span className="flex flex-wrap items-center gap-x-2.5 gap-y-1 @max-[48rem]:col-span-full @max-[48rem]:row-start-4 @max-[48rem]:grid @max-[48rem]:grid-cols-3 @max-[48rem]:justify-items-center @max-[48rem]:rounded-md @max-[48rem]:bg-surface-muted/70 @max-[48rem]:py-1.5">
      {statuses.map((status) => (
        <LiveHint
          key={status.name}
          inLink
          description={status.detail}
          className={cn(
            "inline-flex items-center gap-1 whitespace-nowrap @max-[48rem]:flex-col @max-[48rem]:gap-0.5",
            status.tone === "neutral"
              ? "text-muted"
              : status.tone === "success"
                ? "text-secondary"
                : tones[status.tone],
          )}
        >
          <span className="inline-flex items-center gap-1">
            <Mark status={status} />
            {status.name}
          </span>
          <span className="@[48rem]:sr-only">{status.label}</span>
        </LiveHint>
      ))}
    </span>
  );
}

export function TabStatus({ status }: { status: ReadingStatus }) {
  return (
    <span
      aria-hidden
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap text-xs font-normal",
        tones[status.tone],
      )}
    >
      <Mark status={status} />
      {status.label}
    </span>
  );
}

export function ReadingUpdate({ status, sessionId }: { status: ReadingStatus; sessionId: string }) {
  if (!status.kind || (status.tone === "success" && !status.recovered)) return null;
  return (
    <div
      className={cn(
        "mx-3 mb-2 flex shrink-0 items-center gap-2 rounded-md bg-surface-muted px-3 text-xs leading-5",
        tones[status.tone],
      )}
    >
      <span role="status" className="min-w-0 flex-1 py-1.5">
        <span className="line-clamp-2" title={status.detail}>
          {status.spinning ? "正在更新，可继续阅读现有内容" : status.detail}
        </span>
      </span>
      <Button asChild variant="ghost" size="compact" className="-mr-2 text-current">
        <Link to={sessionTasksHref(sessionId, { kind: status.kind })}>查看任务</Link>
      </Button>
    </div>
  );
}
