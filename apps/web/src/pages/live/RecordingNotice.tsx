import type { ApiSchemas } from "../../api/client";

type Session = ApiSchemas["LiveSession"];
const reasons: Record<NonNullable<Session["recording_stop_reason"]>, string> = {
  NETWORK: "媒体连接中断",
  TIMEOUT: "读取媒体超时",
  STREAM_ENDED: "媒体流已结束",
  STATUS_STALE: "直播状态观测已过期",
  AUTH_UNKNOWN: "暂时无法核验授权",
  AUTH_BLOCKED: "授权不可用，请检查平台登录",
  OFFLINE: "检测到平台未开播",
  TARGET_CHANGED: "绑定、授权或场次状态已变化",
  MANUAL: "已手动停止本场录制",
  PERMISSION_DENIED: "媒体服务器拒绝访问",
  PRECHECK: "录制启动检查未通过",
  STORAGE: "存储空间不足",
  FAILURE: "录制或封存失败",
};

export function RecordingNotice({
  session,
  detail = false,
}: {
  session: Session;
  detail?: boolean;
}) {
  const {
    recording_state: state,
    recording_stop_reason: reason,
    reconnect_attempt: attempt = 0,
  } = session;
  const running = ["RECORDING", "STARTING", "STOPPING"].includes(state);
  const live =
    session.session_state === "ACTIVE" && session.platform_state === "LIVE" && !session.ended_at;
  const warn = live && !running && reason !== "MANUAL";
  const count = attempt > 0 ? "自动重连 " + String(attempt) + "/3" : "";
  if (!detail)
    return warn ? <span className="font-medium text-warning">直播中但未录制</span> : null;
  if (!warn && !count && (!reason || running)) return null;
  return (
    <div
      role={warn ? "alert" : "status"}
      className={
        warn
          ? "mt-3 rounded-md bg-warning/10 px-3 py-2 text-sm text-warning"
          : "mt-2 text-xs text-secondary"
      }
    >
      {[warn ? "直播中但未录制" : "", !running && reason ? reasons[reason] : "", count]
        .filter(Boolean)
        .join(" · ")}
    </div>
  );
}
