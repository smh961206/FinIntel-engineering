import { CircleAlert, Info, RefreshCw } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { cn } from "../../lib/utils";
import { StatusBadge, type StatusTone } from "../../components/ui/badge";
import { LiveHint } from "./LiveHint";
import { recordingInputStalled, recordingStatus, sessionStatus } from "./sessionPresentation";

type Session = ApiSchemas["LiveSession"];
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
  badge,
}: {
  session: Session;
  detail?: boolean;
  summaryOnly?: boolean;
  badge?: { sessionLabel: string | null; sessionTone: StatusTone };
}) {
  const { recording_state: state, reconnect_attempt: attempt = 0 } = session;
  const running = ["RECORDING", "STARTING", "STOPPING"].includes(state);
  const stalled = recordingInputStalled(session);
  const recording = state === "RECORDING" && !stalled;
  const validation = session.recording_validation_state;
  const validationText =
    validation === "PENDING"
      ? running && !stalled
        ? "媒体核验待完成，录制继续"
        : "录像媒体核验待完成"
      : validation === "PARTIAL"
        ? "录像已核验，部分直播分片待复核"
        : "";
  const reason = running ? null : session.recording_stop_reason;
  // 等待重连的运行已经封存，手停只增加标记，不再改变运行状态。
  const { manual, label } = recordingStatus(session);
  const shownLabel = validationText
    ? `${label} · ${validation === "PARTIAL" ? "分片待复核" : "媒体待核验"}`
    : label;
  const retrying = state === "RETRY_WAIT";
  const live = sessionStatus(session).state === "LIVE" && !session.ended_at;
  const warn = live && !running && !retrying && reason !== "MANUAL";
  const attention =
    stalled ||
    !!validationText ||
    warn ||
    (!manual && ["FAILED", "INTERRUPTED", "PERMISSION_REVIEW", "RECONNECT_WAIT"].includes(state));
  const message = manual ? "已手动停止本场录制" : reason ? reasons[reason] : "";
  const stallMessage = stalled ? "暂未收到新媒体，已录时长仅显示已确认的进度" : "";
  const count = attempt > 0 ? `累计自动重试 ${attempt} 次` : "";
  const countExplanation = count ? "包含启动预检和录制中断后的自动尝试。" : "";
  const retryReason = reason === "PRECHECK" ? "上次启动预检未通过" : message || "上次尝试未成功";
  const retryExplanation = `${retryReason}；系统会在下一轮确认仍在直播后继续自动尝试，不需要手动操作。`;
  const heading = retrying
    ? live
      ? "直播中，等待自动重试"
      : "等待平台确认直播后自动重试"
    : warn
      ? "直播中但未录制"
      : stallMessage || message || validationText;
  const explanation = manual
    ? "本场不会自动重录，监控设置不变。"
    : retrying
      ? retryExplanation
      : warn && message;
  const Icon = attention ? CircleAlert : retrying || (attempt && !manual) ? RefreshCw : Info;
  const color = cn(
    recording && "text-accent",
    retrying && "text-accent",
    attention && "text-warning",
    manual && "text-secondary",
  );

  const dot =
    (detail || badge) && recording ? (
      <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-red-500" />
    ) : null;
  const combinedBadge = badge ? (
    <StatusBadge
      tone={attention ? "warning" : retrying ? "accent" : badge.sessionTone}
      recording={recording}
    >
      <span>{badge.sessionLabel ? `${badge.sessionLabel} · ${shownLabel}` : shownLabel}</span>
    </StatusBadge>
  ) : null;
  if (summaryOnly) {
    const description = [
      heading,
      explanation,
      heading !== validationText && validationText,
      count,
      countExplanation,
    ]
      .filter(Boolean)
      .join("，");
    return (
      <span
        className={cn("inline-flex items-center gap-1 font-medium", color)}
        title={description || undefined}
      >
        {attention && <CircleAlert aria-hidden className="size-3.5 shrink-0" />}
        {shownLabel}
        {description && <span className="sr-only">，{description}</span>}
      </span>
    );
  }

  if (!heading && !count) {
    if (combinedBadge) return combinedBadge;
    return (
      <span className={cn("inline-flex items-center gap-1 font-medium", color)}>
        {dot}
        {attention && <CircleAlert aria-hidden className="size-3.5 shrink-0" />}
        {shownLabel}
      </span>
    );
  }

  return (
    <>
      {detail && (
        <span role={warn ? "alert" : "status"} className="sr-only">
          {[
            heading,
            explanation,
            heading !== validationText && validationText,
            count,
            countExplanation,
          ]
            .filter(Boolean)
            .join("，")}
        </span>
      )}
      <LiveHint
        inLink={!detail}
        className={
          badge
            ? "max-w-full rounded-full hover:opacity-80"
            : cn(
                "inline-flex items-center gap-1 text-xs font-medium",
                detail && "rounded-md px-1.5 leading-5",
                detail &&
                  (attention
                    ? "bg-warning/10 hover:bg-warning/15"
                    : "bg-surface-muted hover:bg-border/70"),
                color,
              )
        }
        description={
          <>
            {heading && <span className="block font-medium text-ink">{heading}</span>}
            {explanation && <span className="block">{explanation}</span>}
            {validationText && heading !== validationText && (
              <span className="block">{validationText}</span>
            )}
            {count && <span className="block tabular-nums">{count}</span>}
            {countExplanation && <span className="block">{countExplanation}</span>}
          </>
        }
      >
        {combinedBadge ?? (
          <>
            {dot ?? <Icon aria-hidden className="size-3.5 shrink-0" />}
            {shownLabel}
          </>
        )}
      </LiveHint>
    </>
  );
}
