import { CircleAlert, Info, RefreshCw } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { cn } from "../../lib/utils";
import { LiveHint } from "./LiveHint";

type Session = ApiSchemas["LiveSession"];
const labels: Record<string, string> = {
  NOT_RECORDED: "未录制",
  STARTING: "启动中",
  RECORDING: "录制中",
  RECONNECT_WAIT: "等待重连",
  STOPPING: "封存中",
  STOPPED: "已停止",
  FAILED: "录制失败",
  INTERRUPTED: "录制中断",
  PERMISSION_REVIEW: "需核查权限",
};

const reasons: Record<NonNullable<Session["recording_stop_reason"]>, string> = {
  NETWORK: "媒体连接中断",
  TIMEOUT: "读取媒体超时",
  STREAM_ENDED: "媒体流已结束",
  STATUS_STALE: "上次直播检测结果已过期",
  AUTH_UNKNOWN: "暂时无法核验授权",
  AUTH_BLOCKED: "授权不可用，请检查平台登录",
  OFFLINE: "停录时检测到平台未开播",
  TARGET_CHANGED: "绑定、授权或场次状态已变化",
  MANUAL: "已请求手动停录",
  PERMISSION_DENIED: "媒体服务器拒绝访问",
  PRECHECK: "录制启动检查未通过",
  STORAGE: "存储空间不足",
  FAILURE: "录制或封存失败",
};

export function RecordingNotice({
  session,
  detail = false,
  summaryOnly = false,
}: {
  session: Session;
  detail?: boolean;
  summaryOnly?: boolean;
}) {
  const { recording_state: state, reconnect_attempt: attempt = 0 } = session;
  const running = ["RECORDING", "STARTING", "STOPPING"].includes(state);
  const reason = running ? null : session.recording_stop_reason;
  // 等待重连的运行已经封存，手停只增加标记，不再改变运行状态。
  const manual = reason === "MANUAL" && (state === "STOPPED" || state === "RECONNECT_WAIT");
  const live =
    session.session_state === "ACTIVE" && session.platform_state === "LIVE" && !session.ended_at;
  const warn = live && !running && reason !== "MANUAL";
  const attention =
    warn ||
    (!manual && ["FAILED", "INTERRUPTED", "PERMISSION_REVIEW", "RECONNECT_WAIT"].includes(state));
  const label = manual ? "手动停录" : (labels[state] ?? state);
  const message = manual ? "已手动停止本场录制" : reason ? reasons[reason] : "";
  const count = attempt > 0 ? `自动重连 ${attempt}/3` : "";
  const heading = warn ? "直播中但未录制" : message;
  const explanation = manual ? "本场不会自动重录，监控设置不变。" : warn && message;
  const Icon = attention ? CircleAlert : attempt && !manual ? RefreshCw : Info;
  const color = cn(
    state === "RECORDING" && "text-accent",
    attention && "text-warning",
    manual && "text-secondary",
  );

  const dot =
    detail && state === "RECORDING" ? (
      <span aria-hidden className="size-1.5 rounded-full bg-red-500" />
    ) : null;
  if (summaryOnly) {
    const description = [heading, explanation, count].filter(Boolean).join("，");
    return (
      <span
        className={cn("inline-flex items-center gap-1 font-medium", color)}
        title={description || undefined}
      >
        {attention && <CircleAlert aria-hidden className="size-3.5 shrink-0" />}
        {label}
        {description && <span className="sr-only">，{description}</span>}
      </span>
    );
  }

  if (!heading && !count) {
    return (
      <span className={cn("inline-flex items-center gap-1 font-medium", color)}>
        {dot}
        {attention && <CircleAlert aria-hidden className="size-3.5 shrink-0" />}
        {label}
      </span>
    );
  }

  return (
    <>
      {detail && (
        <span role={warn ? "alert" : "status"} className="sr-only">
          {[heading, explanation, count].filter(Boolean).join("，")}
        </span>
      )}
      <LiveHint
        inLink={!detail}
        className={cn(
          "inline-flex items-center gap-1 text-xs font-medium",
          detail && "rounded-md px-1.5 leading-5",
          detail &&
            (attention
              ? "bg-warning/10 hover:bg-warning/15"
              : "bg-surface-muted hover:bg-border/70"),
          color,
        )}
        description={
          <>
            {heading && <span className="block font-medium text-ink">{heading}</span>}
            {explanation && <span className="block">{explanation}</span>}
            {count && <span className="block tabular-nums">{count}</span>}
          </>
        }
      >
        {dot ?? <Icon aria-hidden className="size-3.5 shrink-0" />}
        {label}
        {detail && attempt > 0 && !manual && (running || state === "RECONNECT_WAIT") && (
          <span className="hidden @[42rem]:inline tabular-nums">{attempt}/3</span>
        )}
      </LiveHint>
    </>
  );
}
