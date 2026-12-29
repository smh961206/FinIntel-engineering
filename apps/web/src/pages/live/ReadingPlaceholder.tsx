import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { ReadingStatus } from "./readingStatus";
import type { PanelName } from "./sessionPresentation";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";

const action = "px-2 pointer-coarse:h-11";
const primary = "text-accent hover:bg-accent-soft hover:text-accent-hover";

// 仅页签显示动效。正文用空心轮廓表示等待，用实线表示处理，避免模拟实际进度。
function ReadingArt({ panel, waiting }: { panel: PanelName; waiting: boolean }) {
  if (panel === "时间轴")
    return (
      <>
        <path d="M10 26H66" strokeDasharray={waiting ? "3 5" : undefined} />
        <path d="M10 17V11M38 35V41M66 17V11" opacity=".32" />
        <g fill={waiting ? "var(--color-surface)" : "currentColor"}>
          <circle cx="10" cy="26" r="4" />
          <circle cx="38" cy="26" r="4" />
          <circle cx="66" cy="26" r="4" />
        </g>
        <circle cx="38" cy="26" r="11" fill="currentColor" opacity=".1" stroke="none" />
      </>
    );
  if (panel === "逐字稿") {
    const bars = waiting ? [2, 4, 9, 5, 2, 3, 6, 4, 2] : [3, 9, 15, 7, 19, 11, 6, 12, 3];
    return bars.map((height, index) => (
      <path
        key={index}
        d={`M${10 + index * 7} ${26 - height}v${2 * height}`}
        strokeWidth="4"
        opacity={index % 2 ? 0.5 : 1}
      />
    ));
  }
  return (
    <>
      <path
        d="M24 4H45L56 15V43Q56 48 51 48H25Q20 48 20 43V9Q20 4 24 4Z"
        fill="currentColor"
        fillOpacity=".06"
        strokeOpacity=".5"
      />
      <path d="M45 5V12Q45 15 48 15H55" opacity=".5" />
      <path d="M28 17H36" strokeWidth="3" />
      <path
        d="M28 25H48M28 31H48M28 37H40"
        strokeDasharray={waiting ? "2 4" : undefined}
        opacity={waiting ? 0.55 : 0.85}
      />
    </>
  );
}

export function ReadingPlaceholder({
  panel,
  status,
  title,
  description,
  timing,
  taskHref,
  openTimeline,
  retryAction,
}: {
  panel: PanelName;
  status: Pick<ReadingStatus, "label" | "tone" | "spinning" | "waiting">;
  title: string;
  description?: string | undefined;
  timing?: string | undefined;
  taskHref?: string | undefined;
  retryAction?: ReactNode;
  openTimeline?: (() => void) | undefined;
}) {
  const { tone, label } = status;
  const waiting = status.waiting || (tone === "accent" && !status.spinning);
  return (
    <div className="flex min-h-full shrink-0 flex-col items-center justify-center gap-3 px-2 py-4 text-center [@container_reading_(height<14rem)]:gap-1 [@container_reading_(height<14rem)]:py-1">
      <div
        role={tone === "danger" || !!retryAction ? "alert" : "status"}
        aria-description={label}
        className="flex w-full max-w-sm flex-col items-center [overflow-wrap:anywhere]"
      >
        <div
          aria-hidden
          data-reading-placeholder={panel}
          className="mb-3 text-muted/65 [@container_reading_(height<14rem)]:mb-1 [@container_reading_(height<14rem)]:[&>svg]:h-9 [@container_reading_(height<10rem)]:hidden"
        >
          <svg
            width="76"
            height="52"
            viewBox="0 0 76 52"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <ReadingArt panel={panel} waiting={waiting} />
          </svg>
        </div>
        <h3 className="text-balance text-base font-semibold leading-6 text-ink">{title}</h3>
        {description && (
          <p className="mt-1 text-balance text-sm leading-5 text-secondary">{description}</p>
        )}
        {timing && <p className="mt-1 text-xs leading-5 tabular-nums text-muted">{timing}</p>}
      </div>
      {retryAction}
      {(openTimeline || taskHref) && (
        <div className="flex flex-wrap items-center justify-center gap-x-1">
          {openTimeline && (
            <Button
              variant="ghost"
              className={cn(action, !taskHref && primary)}
              onClick={openTimeline}
            >
              查看时间轴
            </Button>
          )}
          {taskHref && (
            <Button asChild variant="ghost" className={cn(action, primary)}>
              <Link to={taskHref}>查看任务</Link>
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

// 读取失败只重读资源。刷新或续页失败时保留已有正文和原位置。
export function ReadingFailure({
  panel,
  stale,
  message,
  retrying,
  retry,
}: {
  panel: PanelName;
  stale: boolean;
  message?: string;
  retrying: boolean;
  retry: () => void;
}) {
  const name = panel === "总结" ? "整场总结" : panel;
  const retryAction = (
    <Button
      variant="ghost"
      size={stale || message ? "compact" : "default"}
      aria-label={"重试" + name}
      aria-busy={retrying}
      disabled={retrying}
      className={cn(action, primary)}
      onClick={retry}
    >
      {retrying ? "正在重试" : "重试"}
    </Button>
  );
  if (stale || message) {
    return (
      <div
        role={stale ? "status" : "alert"}
        className="flex flex-wrap items-center gap-x-2 text-xs text-secondary"
      >
        {message ?? name + "刷新失败，仍显示上次结果"}
        {retryAction}
      </div>
    );
  }
  return (
    <ReadingPlaceholder
      panel={panel}
      status={{ tone: "warning", label: "读取失败" }}
      title={name + "读取失败"}
      retryAction={retryAction}
    />
  );
}
