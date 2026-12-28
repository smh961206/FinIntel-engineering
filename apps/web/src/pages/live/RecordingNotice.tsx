import { CircleAlert, Info, RefreshCw } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { cn } from "../../lib/utils";
import { StatusBadge, type StatusTone } from "../../components/ui/badge";
import { LiveHint } from "./LiveHint";
import {
  archiveFailure,
  recordingInputStalled,
  recordingStatus,
  sessionStatus,
} from "./sessionPresentation";

type Session = ApiSchemas["LiveSession"];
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
  const { recording_state: state } = session;
  const running = ["RECORDING", "STARTING", "STOPPING"].includes(state);
  const stalled = recordingInputStalled(session);
  const recording = state === "RECORDING" && !stalled;
  const reason = running ? null : session.recording_stop_reason;
  // 等待重连的运行已经封存，手停只增加标记，不再改变运行状态。
  const { manual, label } = recordingStatus(session);
  const retrying = state === "RETRY_WAIT";
  const live = sessionStatus(session).state === "LIVE" && !session.ended_at;
  const warn = live && !running && !retrying && reason !== "MANUAL";
  const attention =
    stalled ||
    warn ||
    (!manual && ["FAILED", "INTERRUPTED", "PERMISSION_REVIEW", "RECONNECT_WAIT"].includes(state));
  const message = manual
    ? "已手动停止本场录制"
    : reason === "MANUAL"
      ? "已请求手动停录"
      : reason === "STREAM_ENDED"
        ? "媒体流已结束"
        : reason && attention && detail
          ? "详情请查看录制诊断"
          : "";
  const stallMessage = stalled ? "暂未收到新媒体，已录时长仅显示已确认的进度" : "";
  const sealing =
    session.recording_validation_state === "PENDING" &&
    !archiveFailure(session) &&
    reason !== "FAILURE"
      ? "本地流已保存，正在封存"
      : "";
  const retryExplanation = "系统会在下一轮确认仍在直播后继续自动尝试，不需要手动操作。";
  const heading = retrying
    ? live
      ? "直播中，等待自动重试"
      : "等待平台确认直播后自动重试"
    : warn
      ? "直播中但未录制"
      : sealing || stallMessage || message;
  const explanation = manual
    ? "本场不会自动重录，监控设置不变。"
    : retrying
      ? retryExplanation
      : warn && message;
  const Icon = attention ? CircleAlert : retrying ? RefreshCw : Info;
  const color = cn(
    recording && "text-accent",
    retrying && "text-accent",
    attention && "text-warning",
    manual && "text-secondary",
  );

  const dot =
    (detail || badge) && recording ? (
      <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-recording" />
    ) : null;
  const combinedBadge = badge ? (
    <StatusBadge
      tone={attention ? "warning" : retrying ? "accent" : badge.sessionTone}
      recording={recording}
    >
      <span>{badge.sessionLabel ? `${badge.sessionLabel} · ${label}` : label}</span>
    </StatusBadge>
  ) : null;
  const description = [heading, explanation].filter(Boolean).join("，");
  if (summaryOnly) {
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

  if (!heading) {
    if (combinedBadge) return combinedBadge;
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
          {description}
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
            <span className="block font-medium text-ink">{heading}</span>
            {explanation && <span className="block">{explanation}</span>}
          </>
        }
      >
        {combinedBadge ?? (
          <>
            {dot ?? <Icon aria-hidden className="size-3.5 shrink-0" />}
            {label}
          </>
        )}
      </LiveHint>
    </>
  );
}
