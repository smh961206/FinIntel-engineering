import type { ApiSchemas } from "../../api/client";
import { formatBeijingTime } from "../../lib/utils";
import { platform } from "../creatorConfig";
import { failedGroups, stageFailed } from "./stageStatus";
import { offset } from "./playbackTime";
import { liveSourceName, liveTitle } from "./sessionTitle";

type Session = ApiSchemas["LiveSession"];

const sessionLabels: Record<string, string> = {
  LIVE: "直播中",
  OFFLINE: "未开播",
  ACTIVE: "进行中",
  SUSPECT_END: "等待下播确认",
  CLOSED: "已结束",
  FINALIZING: "收尾中",
  INTERRUPTED: "已停止跟踪",
};

const recordingLabels: Record<string, string> = {
  NOT_RECORDED: "未录制",
  STARTING: "启动中",
  RECORDING: "录制中",
  RECONNECT_WAIT: "等待重连",
  RETRY_WAIT: "等待自动重试",
  STOPPING: "封存中",
  STOPPED: "已停止",
  RECOVERED: "已恢复",
  FAILED: "录制失败",
  INTERRUPTED: "录制中断",
  PERMISSION_REVIEW: "需核查权限",
};

export function awaitingEndConfirmation(s: Session) {
  if (s.session_state !== "ACTIVE" || s.ended_at) return false;
  // 平台可能先确认离线，录制仍在接收尾片。重新确认 LIVE 时不沿用旧的 OFFLINE 停录原因。
  return (
    s.platform_state === "OFFLINE" ||
    (s.platform_state === "UNKNOWN" &&
      s.recording_state === "STOPPED" &&
      s.recording_stop_reason === "OFFLINE") ||
    (s.recording_state === "STOPPED" &&
      s.recording_stop_reason === "STREAM_ENDED" &&
      !(s.platform_state === "LIVE" && s.recording_live_after_stop) &&
      (s.recorded_ms > 0 || s.recording_validation_state === "PENDING"))
  );
}

export function sessionStatus(s: Session) {
  // 离线观测和媒体结束都不能单独证明本场已关场。
  if (awaitingEndConfirmation(s)) return { state: "SUSPECT_END", label: "等待下播确认" };
  if (s.session_state === "ACTIVE" && !s.ended_at && s.platform_state === "UNKNOWN") {
    return { state: "UNKNOWN", label: "直播状态待确认" };
  }
  const state =
    s.session_state === "ACTIVE" && !s.ended_at && s.platform_state === "LIVE"
      ? "LIVE"
      : s.session_state;
  return { state, label: state === "UNKNOWN" ? null : (sessionLabels[state] ?? state) };
}

export function recordingInputStalled(s: Session) {
  return !s.ended_at && s.recording_state === "RECORDING" && s.recording_input_stalled === true;
}

// 只归因当前运行。历史失败不能覆盖后续成功续录，已登记片段仍以回放索引为准。
export function archiveFailure(s: Session) {
  const run = s.recording_runs?.at(-1);
  if (!["INTERRUPTED", "FAILED"].includes(s.recording_state) || run?.retired) return false;
  const error = run ? run.stop_error : s.recording_quality?.stop_error;
  return error?.stage === "FINALIZE" || error?.stage === "PUBLISH";
}

function stoppedNormally(s: Session) {
  return (
    s.recording_state === "STOPPED" &&
    (!s.recording_stop_reason || ["OFFLINE", "STREAM_ENDED"].includes(s.recording_stop_reason))
  );
}

// 下播由平台和场次共同确认。独立登记修复的是封存结果，不代表直播曾中断。
export function endedWithRecording(s: Session) {
  return (
    s.session_state === "CLOSED" &&
    s.platform_state === "OFFLINE" &&
    !!s.ended_at &&
    s.recorded_ms > 0 &&
    ((s.recording_state === "RECOVERED" && !s.recording_stop_reason) || stoppedNormally(s))
  );
}

export function recordingStatus(s: Session) {
  if (endedWithRecording(s)) return { manual: false, label: "已录制" };
  if (archiveFailure(s)) return { manual: false, label: "录像封存失败" };
  // 列表不含逐次错误，待核验不能断言曾经断流。详情有明确的取流错误时仍按原故障展示。
  if (
    s.platform_state === "OFFLINE" &&
    s.recording_state === "INTERRUPTED" &&
    s.recording_validation_state === "PENDING" &&
    s.recording_stop_reason === "FAILURE" &&
    !s.recording_runs?.at(-1)?.stop_error &&
    !s.recording_quality?.stop_error
  )
    return { manual: false, label: "录像待核查" };
  if (s.recording_state === "RECOVERED" && s.recording_validation_state === "PARTIAL")
    return { manual: false, label: "录像已恢复" };
  if (recordingInputStalled(s)) return { manual: false, label: "媒体接收停滞" };
  // 累计重试次数只说明过去发生过重试。只有服务端明确返回 RETRY_WAIT 才预告续录。
  const interrupted =
    s.session_state === "ACTIVE" &&
    !s.ended_at &&
    s.platform_state === "LIVE" &&
    s.recording_state === "STOPPED" &&
    (s.recording_stop_reason === "NETWORK" || s.recording_stop_reason === "TIMEOUT");
  const state = interrupted ? "INTERRUPTED" : s.recording_state;
  const manual =
    s.recording_stop_reason === "MANUAL" && (state === "STOPPED" || state === "RECONNECT_WAIT");
  return { manual, label: manual ? "手动停录" : (recordingLabels[state] ?? state) };
}

export function showsRecordingStatus(s: Session) {
  const ended = !!s.ended_at || s.session_state === "CLOSED";
  return (
    s.recording_state !== "UNKNOWN" &&
    !endedWithRecording(s) &&
    !(ended && (stoppedNormally(s) || s.recording_state === "NOT_RECORDED"))
  );
}

export function showsRecordedDuration(s: Session) {
  return (
    s.recording_state !== "NOT_RECORDED" && (s.recorded_ms > 0 || s.recording_state === "RECORDING")
  );
}

export type SessionStateFilter =
  "all" | "ACTIVE" | "CLOSED" | "INTERRUPTED" | "recorded" | "recording_error";

export function matchesSessionStateFilter(s: Session, state: SessionStateFilter): boolean {
  if (state === "all") return true;
  if (state === "ACTIVE") {
    return ["ACTIVE", "SUSPECT_END", "FINALIZING"].includes(s.session_state);
  }
  if (state === "recorded") return s.recorded_ms > 0;
  if (state === "recording_error") {
    return ["FAILED", "INTERRUPTED", "PERMISSION_REVIEW"].includes(s.recording_state);
  }
  return s.session_state === state;
}

export function sessionTimes(s: Session) {
  const time = s.started_at ?? s.detected_at;
  const start = formatBeijingTime(time);
  const end = s.ended_at ? formatBeijingTime(s.ended_at) : null;
  const startKind = s.started_at ? "开播" : "发现";
  const interrupted = s.session_state === "INTERRUPTED";
  let endLabel = end;
  if (end && start.slice(0, 4) === end.slice(0, 4)) {
    if (start.slice(0, 10) === end.slice(0, 10)) endLabel = end.slice(11);
    else if (start.slice(0, 7) === end.slice(0, 7)) endLabel = end.slice(8);
    else endLabel = end.slice(5);
  }
  const range = `${start}${end ? ` - ${endLabel}` : ""}`;
  return { time, start, end, endLabel, startKind, interrupted, range };
}

export function liveDelay(s: Session) {
  return !s.ended_at && s.session_state !== "CLOSED" && s.lag_ms !== null && s.lag_ms > 90000
    ? `AI 延迟 ${(s.lag_ms / 1000).toFixed(1)} 秒`
    : null;
}

export function sessionAINotices(s: Session) {
  const notices: { text: string; warning: boolean }[] = [];
  const progress = s.analysis_progress;
  const failed =
    progress?.summary_state === "FAILED" ||
    s.stage_health?.some(stageFailed) ||
    failedGroups(s).length > 0;
  const reconcile =
    progress?.summary_wait_reason === "RECONCILE" ||
    s.stage_health?.some((row) => row.reconciling > 0);
  if (failed || (s.ai_state === "FAILED" && !s.stage_health?.length && !progress))
    notices.push({ text: "AI 处理失败", warning: true });
  if (reconcile) notices.push({ text: "AI 待对账", warning: true });
  // 旧列表的混合汇总不能单独证明成功或失败。
  else if (s.ai_state === "PARTIAL_SUCCESS" && !s.stage_health?.length && !progress && !failed)
    notices.push({ text: "AI 结果待核对", warning: false });
  else if (["RUNNING", "PROCESSING"].includes(s.ai_state))
    notices.push({ text: "AI 处理中", warning: false });
  const delay = liveDelay(s);
  if (delay) notices.push({ text: delay, warning: true });
  return notices;
}

export function matchesLiveSession(
  s: Session,
  query: string,
  ...relatedNames: (string | null | undefined)[]
) {
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!terms.length) return true;
  const { start, end, range, startKind } = sessionTimes(s);
  const { label } = sessionStatus(s);
  const recording = s.recording_state !== "UNKNOWN" ? recordingStatus(s).label : null;
  const duration = showsRecordedDuration(s) ? offset(s.recorded_ms) : null;
  const estimate =
    s.recording_state === "RECORDING" &&
    !recordingInputStalled(s) &&
    s.recording_validation_state !== "PENDING" &&
    s.recording_estimate_ms != null
      ? offset(s.recording_estimate_ms)
      : null;
  const values = [
    liveTitle(s),
    liveSourceName(s),
    s.creator_name,
    ...relatedNames,
    platform[s.platform],
    s.platform,
    s.platform_state,
    s.session_state,
    s.recording_state,
    s.ai_state,
    s.recording_stop_reason,
    `#${s.id}`,
    s.started_at,
    s.ended_at,
    s.detected_at,
    start,
    end,
    range,
    startKind,
    endedWithRecording(s) ? "已下播" : null,
    label,
    recording,
    label && recording ? `${label} · ${recording}` : null,
    s.session_state === "ACTIVE" ? "进行中" : null,
    s.recorded_ms > 0 ? "已录制" : null,
    duration,
    estimate,
    duration && `已录 ${duration}`,
    ...sessionAINotices(s).map(({ text }) => text),
  ]
    .filter((value): value is string => !!value)
    .map((value) => value.toLowerCase());
  return terms.every((term) => values.some((value) => value.includes(term)));
}

// 总结查询与阅读入口必须使用同一关场条件。单独一次离线观测不能确认下播。
export function canReadSummary(
  session: Pick<Session, "ended_at" | "platform_state" | "session_state">,
) {
  return (
    !!session.ended_at &&
    session.platform_state === "OFFLINE" &&
    ["FINALIZING", "CLOSED"].includes(session.session_state)
  );
}

const livePanels = ["时间轴", "逐字稿"] as const;
const endedPanels = ["总结", ...livePanels] as const;
export type PanelName = (typeof endedPanels)[number];
export const defaultReadingPanel: PanelName = "逐字稿";

export function readingPanels(ended: boolean): readonly PanelName[] {
  return ended ? endedPanels : livePanels;
}
