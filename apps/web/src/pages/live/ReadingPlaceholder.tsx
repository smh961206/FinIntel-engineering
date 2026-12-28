import { ListChecks, ListTree, type LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";
import type { StatusTone } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";

const action = "gap-1.5 px-2 pointer-coarse:h-11";
const primary = "text-accent hover:bg-accent-soft hover:text-accent-hover";

// 页签负责显示运行状态。正文插图只标识内容类型，空间不足时让位给文字和操作。
export function ReadingPlaceholder({
  icon: Icon,
  title,
  description,
  timing,
  label,
  tone,
  taskHref,
  openTimeline,
}: {
  icon: LucideIcon;
  title: string;
  description?: string | undefined;
  timing?: string | undefined;
  label?: string | undefined;
  tone?: StatusTone | undefined;
  taskHref?: string | undefined;
  openTimeline?: (() => void) | undefined;
}) {
  const warning = tone === "warning" || tone === "danger";
  const prioritizeTask = taskHref && (!openTimeline || tone === "danger");
  return (
    <div className="flex min-h-full shrink-0 flex-col items-center justify-center gap-3 px-2 py-4 text-center [@container_reading_(height<14rem)]:gap-1 [@container_reading_(height<14rem)]:py-1">
      <div
        role={tone === "danger" ? "alert" : "status"}
        aria-description={label}
        className="flex w-full max-w-sm flex-col items-center [overflow-wrap:anywhere]"
      >
        <div
          aria-hidden
          data-reading-placeholder
          className={cn(
            "relative mb-4 h-11 w-9 [@container_reading_(height<14rem)]:hidden",
            warning ? "text-warning" : tone === "accent" ? "text-accent" : "text-muted",
          )}
        >
          <span className="absolute inset-0 -translate-x-1 -rotate-12 rounded-md border border-current/15 bg-current/10" />
          <span className="absolute inset-0 grid place-items-center rounded-md border border-current/35 bg-surface">
            <Icon className="size-5" strokeWidth={1.7} />
          </span>
        </div>
        <h3
          className={cn(
            "text-balance text-base font-semibold leading-6",
            warning ? "text-warning" : "text-ink",
          )}
        >
          {title}
        </h3>
        {description && (
          <p className="mt-1 text-balance text-sm leading-5 text-secondary">{description}</p>
        )}
        {timing && <p className="mt-1 text-xs leading-5 tabular-nums text-muted">{timing}</p>}
      </div>
      {(openTimeline || taskHref) && (
        <div className="flex flex-wrap items-center justify-center gap-x-1">
          {openTimeline && (
            <Button
              variant="ghost"
              className={cn(action, !prioritizeTask && primary)}
              onClick={openTimeline}
            >
              <ListTree aria-hidden /> 查看时间轴
            </Button>
          )}
          {taskHref && (
            <Button asChild variant="ghost" className={cn(action, prioritizeTask && primary)}>
              <Link to={taskHref}>
                <ListChecks aria-hidden /> 查看任务
              </Link>
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
