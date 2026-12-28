import type { ApiSchemas } from "../../api/client";
type Session = ApiSchemas["LiveSession"];

export const reasons: Record<NonNullable<Session["recording_stop_reason"]>, string> = {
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
  FAILURE: "录制流程异常结束",
};

export function stopErrorLabel(error: ApiSchemas["RecordingStopError"]) {
  const stages = {
    PRECHECK: "启动检查",
    CAPTURE: "录制采集",
    FINALIZE: "录像封存",
    PUBLISH: "清单发布",
  };
  const exceptionLabels: Record<string, string> = {
    InputJournalReadIncomplete: "原始媒体缓冲读取不完整",
    InputJournalWriteInterrupted: "原始媒体缓冲写入中断",
    FlvContinuityError: "FLV 连续性核验失败",
    SpoolTimelineError: "媒体分片时间轴校验失败",
    RecorderProcessFailed: "录制子进程异常退出",
    MediaPermissionDenied: "媒体访问权限被拒绝",
    StoragePressure: "录制存储空间不足",
    OperationalError: "数据库操作失败",
    RecordingDatabaseBusy: "数据库持续繁忙，录制状态写入未完成",
  };
  const kind = error.exception_type;
  const exception = kind && exceptionLabels[kind] ? `${exceptionLabels[kind]}（${kind}）` : kind;
  return [
    error.stage && stages[error.stage],
    exception,
    error.errno != null && [error.errno_name, `errno ${error.errno}`].filter(Boolean).join(" / "),
    error.ffmpeg_error_code &&
      (kind === "FlvContinuityError"
        ? `另有处理器记录（FFmpeg ${error.ffmpeg_error_code}）`
        : `FFmpeg ${error.ffmpeg_error_code}`),
    error.ffmpeg_exit_code != null && `退出码 ${error.ffmpeg_exit_code}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

export function candidateFailureLabel(value: string) {
  const [protocol, code] = value.split(":");
  const labels: Record<string, string> = {
    IPC_TIMEOUT: "本地媒体出口通信超时",
    IPC_EOF: "本地媒体出口连接提前关闭",
    IPC_UNAVAILABLE: "本地媒体出口连接不可用",
    DNS_NAME_NOT_FOUND: "DNS 域名解析失败",
    DNS_TIMEOUT: "DNS 解析超时",
    HEADER_INTERRUPTED: "读取 FLV 头部中断",
    NOT_FOUND: "媒体资源不存在",
    REDIRECT_REJECTED: "媒体重定向未通过校验",
    HLS_REFERENCE_REJECTED: "HLS 资源引用未通过校验",
    FIRST_SEGMENT_STALLED: "首个媒体分片接收停滞",
    FIRST_SEGMENT_FAILED: "首个媒体分片获取失败",
    PLAYLIST_FAILED: "媒体播放清单读取失败",
  };
  return `${protocol} ${labels[code ?? ""] ?? "取流失败"}（${code}）`;
}
