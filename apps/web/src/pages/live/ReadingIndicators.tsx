import { CircleAlert, CircleX, Clock3, LoaderCircle, type LucideIcon } from "lucide-react";
import { cn } from "../../lib/utils";
import { statusColor, type ReadingStatus } from "./readingStatus";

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
