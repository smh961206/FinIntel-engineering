import type { ApiSchemas } from "../../api/client";
import { Badge } from "../../components/ui/badge";
import { cn, formatBeijingTime } from "../../lib/utils";
import { PlatformBadge } from "../creatorUi";
import { offset } from "./playbackTime";

type Session = ApiSchemas["LiveSession"];
const labels: Record<string, string> = {
  NOT_RECORDED: "未录制",
  LIVE: "直播中",
  OFFLINE: "未开播",
  UNKNOWN: "未知",
  ACTIVE: "进行中",
  SUSPECT_END: "等待下播确认",
  CLOSED: "已结束",
  FINALIZING: "收尾中",
  INTERRUPTED: "中断",
  STARTING: "启动中",
  RECORDING: "录制中",
  RECONNECT_WAIT: "等待重连",
  STOPPING: "封存中",
  STOPPED: "已停止",
  FAILED: "失败",
  PERMISSION_REVIEW: "需核查权限",
  RUNNING: "处理中",
  SUCCESS: "已完成",
};

export function SessionBadge({ state }: { state: string }) {
  return (
    <Badge
      className={cn(
        state === "ACTIVE" && "border-success/20 bg-success/10 text-success",
        ["SUSPECT_END", "INTERRUPTED"].includes(state) &&
          "border-warning/20 bg-warning/10 text-warning",
      )}
    >
      {labels[state] ?? state}
    </Badge>
  );
}

export function SessionInfo({
  session: s,
  name,
  detail = false,
}: {
  session: Session;
  name: string | undefined;
  detail?: boolean;
}) {
  const recording = s.recording_state;
  const time = s.started_at ?? s.detected_at;
  return (
    <div className="grid min-w-0 flex-1 items-center gap-3 @[50rem]:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
      <div className="flex min-w-0 items-start gap-2 @[32rem]:items-center @[32rem]:gap-3">
        <PlatformBadge kind={s.platform} compact={false} />
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-col gap-0.5 @[32rem]:flex-row @[32rem]:items-center @[32rem]:gap-2">
            <span
              className="break-all font-semibold text-ink group-hover:text-accent @[32rem]:truncate"
              title={name}
            >
              {name ?? "直播场次"}
            </span>
            <span className="shrink-0 text-xs tabular-nums text-muted" title={s.id}>
              #{s.id.slice(0, 8)}
            </span>
          </div>
          <div className="flex flex-wrap gap-x-3 text-xs tabular-nums text-secondary max-[420px]:-ml-11">
            <time dateTime={time}>
              {s.started_at ? "开播" : "发现"} {formatBeijingTime(time)}
            </time>
            {detail && s.ended_at && (
              <time dateTime={s.ended_at}>结束 {formatBeijingTime(s.ended_at)}</time>
            )}
          </div>
        </div>
        {!detail && <SessionBadge state={s.session_state} />}
      </div>
      <div className="grid grid-cols-2 gap-x-2 gap-y-1.5 text-xs text-secondary @[32rem]:grid-cols-3">
        <span className={cn(s.platform_state === "LIVE" && "font-medium text-success")}>
          平台 {labels[s.platform_state]}
        </span>
        <span
          className={cn(
            "font-medium",
            recording === "RECORDING" && "text-accent",
            ["FAILED", "PERMISSION_REVIEW", "RECONNECT_WAIT"].includes(recording) && "text-warning",
          )}
        >
          {recording === "NOT_RECORDED" || recording === "RECORDING"
            ? labels[recording]
            : "录制 " + (labels[recording] ?? recording)}
        </span>
        <span className="col-start-1 row-start-2 @[32rem]:col-start-3 @[32rem]:row-start-1">
          AI {labels[s.ai_state] ?? s.ai_state}
        </span>
        {recording !== "NOT_RECORDED" && (
          <span className="col-start-2 row-start-2 tabular-nums">已录 {offset(s.recorded_ms)}</span>
        )}
        <span className="col-start-1 row-start-3 tabular-nums @[32rem]:col-start-3 @[32rem]:row-start-2">
          延迟 {s.lag_ms === null ? "未知" : (s.lag_ms / 1000).toFixed(1) + " 秒"}
        </span>
      </div>
    </div>
  );
}
