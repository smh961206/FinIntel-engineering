import { CircleAlert, CircleX, Clock3, LoaderCircle, type LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { statusColor, type ReadingStatus } from "./readingStatus";
import { sessionTasksHref } from "./sessionTasks";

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
    : status.tone === "accent" || status.waiting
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
