import {
  CircleAlert,
  CircleX,
  Clock3,
  LoaderCircle,
  Sparkles,
  type LucideIcon,
} from "lucide-react";
import { Link } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { LiveHint } from "./LiveHint";
import { listStatus, type ReadingStatus } from "./readingStatus";
import { sessionTasksHref } from "./sessionTasks";

const tones = {
  accent: "text-accent",
  neutral: "text-secondary",
  success: "text-secondary",
  danger: "text-danger",
  warning: "text-warning",
};

function statusColor(status: ReadingStatus) {
  return status.tone === "accent" && !status.spinning ? "text-warning" : tones[status.tone];
}

export function ReadingStages({ session }: { session: ApiSchemas["LiveSession"] }) {
  const statuses = (["逐字稿", "时间轴", "总结"] as const).map((name) => ({
    name,
    ...listStatus(session, name),
  }));
  const [transcript, timeline, summary] = statuses;
  const issue =
    statuses.find((s) => s.tone === "danger") ?? statuses.find((s) => s.tone === "warning");
  const active = statuses.find((s) => s.spinning) ?? statuses.find((s) => s.tone === "accent");
  const needsCheck = statuses.find((s) => s.needsCheck);
  const current = issue ?? active ?? needsCheck;
  const available =
    summary?.tone === "success"
      ? "有总结"
      : timeline?.tone === "success"
        ? "时间轴已处理"
        : transcript?.tone === "success"
          ? "逐字稿已处理"
          : null;
  const label = current ? current.name + current.label : available;
  const details = statuses.map((s) => s.name + " " + s.label).join("，");
  if (!label) return <span className="sr-only">{details}</span>;
  return (
    <LiveHint
      inLink
      className="inline-flex items-center whitespace-nowrap"
      description={
        <span className="grid gap-1">
          {statuses.map((s) => (
            <span className="flex justify-between gap-4" key={s.name}>
              {s.name}
              <span className={statusColor(s)}>{s.label}</span>
            </span>
          ))}
        </span>
      }
    >
      {!current && summary?.tone === "success" ? (
        <Badge aria-hidden className="border-accent/15 bg-accent/7 font-medium text-accent">
          <Sparkles className="size-3.5" />
          {label}
        </Badge>
      ) : (
        <span aria-hidden className={current ? statusColor(current) : "text-muted"}>
          {label}
        </span>
      )}
      <span className="sr-only">{details}</span>
    </LiveHint>
  );
}

export function TabStatus({
  status,
  icon: PanelIcon,
}: {
  status: ReadingStatus;
  icon: LucideIcon;
}) {
  if (status.tone === "success" || status.tone === "neutral")
    return <PanelIcon aria-hidden className="shrink-0" />;
  const Icon = status.spinning
    ? LoaderCircle
    : status.tone === "accent"
      ? Clock3
      : status.tone === "danger"
        ? CircleX
        : CircleAlert;
  return (
    <Icon
      aria-hidden
      strokeWidth={2}
      className={cn("shrink-0", statusColor(status), status.spinning && "motion-safe:animate-spin")}
    />
  );
}

export function ReadingUpdate({ status, sessionId }: { status: ReadingStatus; sessionId: string }) {
  if (!status.kind || status.tone === "success") return null;
  return (
    <div className="mx-4 mb-2 flex shrink-0 items-center gap-2 text-xs leading-5">
      <span role="status" className={cn("min-w-0 flex-1", statusColor(status))}>
        {status.spinning ? "正在更新，可继续阅读现有内容" : status.detail}
      </span>
      <Button asChild variant="ghost" size="compact" className="-mr-2 text-accent">
        <Link to={sessionTasksHref(sessionId, { kind: status.kind })}>查看任务</Link>
      </Button>
    </div>
  );
}
