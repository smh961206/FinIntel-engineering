import {
  Activity,
  CircleAlert,
  CircleCheck,
  ClipboardList,
  Info,
  Radio,
  RotateCcw,
} from "lucide-react";
import { PanelHeading } from "../../components/PanelHeader";
import { useState } from "react";
import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "../../components/ui/dialog";
import { cn } from "../../lib/utils";
import { offset } from "./playbackTime";
import { recordingInputStalled, showsRecordedDuration } from "./sessionPresentation";
import { liveTitle } from "./sessionTitle";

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
  FAILURE: "录制流程异常结束",
};

function stopErrorLabel(error: ApiSchemas["RecordingStopError"]) {
  const stages = {
    PRECHECK: "启动检查",
    CAPTURE: "录制采集",
    FINALIZE: "录像封存",
    PUBLISH: "清单发布",
  };
  const exceptionLabels: Record<string, string> = {
    InputJournalReadIncomplete: "原始媒体缓冲读取不完整",
    InputJournalWriteInterrupted: "原始媒体缓冲写入中断",
    SpoolTimelineError: "媒体分片时间轴校验失败",
    RecorderProcessFailed: "录制子进程异常退出",
    MediaPermissionDenied: "媒体访问权限被拒绝",
    StoragePressure: "录制存储空间不足",
  };
  const kind = error.exception_type;
  const exception = kind && exceptionLabels[kind] ? `${exceptionLabels[kind]}（${kind}）` : kind;
  return [
    error.stage && stages[error.stage],
    exception,
    error.errno != null && [error.errno_name, `errno ${error.errno}`].filter(Boolean).join(" / "),
    error.ffmpeg_error_code && `FFmpeg ${error.ffmpeg_error_code}`,
    error.ffmpeg_exit_code != null && `退出码 ${error.ffmpeg_exit_code}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

function candidateFailureLabel(value: string) {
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

function seconds(ms: number | null) {
  return ms === null ? "暂无记录" : `${(ms / 1000).toFixed(3)} 秒`;
}

export function RecordingDiagnostics({
  session: s,
  gapPending,
}: {
  session: Session;
  gapPending: boolean;
}) {
  const [manual, setManual] = useState<string | null>(null);
  const q = s.recording_quality;
  const reason = s.recording_stop_reason;
  const stopped = !["RECORDING", "STARTING", "STOPPING"].includes(s.recording_state);
  const stopError = q?.stop_error ? stopErrorLabel(q.stop_error) : "";
  const attempts = s.reconnect_attempt ?? 0;
  const rows = [
    ...(s.recording_validation_state === "PARTIAL"
      ? [
          ["正式录像文件", "已独立核验"],
          ["临时直播分片", "部分分片待复核"],
        ]
      : []),
    ...(s.recording_validation_state === "PENDING"
      ? [["录像归档与核验", "尚未完成"]]
      : gapPending && s.recording_validation_state !== "PARTIAL"
        ? [["回放索引", "存在待核验的媒体或归档记录"]]
        : []),
    ...(reason && stopped
      ? [[s.recording_state === "RETRY_WAIT" ? "上次尝试" : "停录原因", reasons[reason]]]
      : []),
    ...(reason && stopped && (stopError || reason === "FAILURE")
      ? [["具体错误", stopError || "历史运行未保存终止异常详情"]]
      : []),
    ...(q?.last_candidate_failure
      ? [["最后一次取流失败", candidateFailureLabel(q.last_candidate_failure)]]
      : []),
    ...(attempts > 0 ? [["累计自动重试", String(attempts) + " 次"]] : []),
  ];

  const span = s.recording_elapsed_ms;
  const input = s.recording_elapsed_estimate_ms;
  const raw =
    s.recording_state === "RECORDING" &&
    !recordingInputStalled(s) &&
    s.recording_validation_state === "PENDING" &&
    input != null &&
    input > (span ?? s.recorded_ms);
  const shown = raw ? input : span;
  const hasSpan = showsRecordedDuration(s) && shown !== undefined && shown > s.recorded_ms;
  if (!hasSpan && !q && !rows.length && !s.analysis_progress) return null;
  return (
    <>
      <Dialog>
        <DialogTrigger className="inline-flex items-center gap-1 rounded py-1 hover:text-accent">
          <Activity aria-hidden className="size-3.5" />
          录制诊断
        </DialogTrigger>
        <DialogContent variant="detail" className="text-sm tabular-nums">
          <DialogHeader className="flex items-center gap-2 pr-14 pl-4 sm:pl-5">
            <DialogTitle icon={Activity} className="shrink-0 whitespace-nowrap">
              录制诊断
            </DialogTitle>
            <span className="inline-flex shrink-0 items-center gap-0.5 rounded-md bg-surface-muted px-1.5 text-xs text-muted">
              <span title={s.id}>#{s.id.slice(0, 8)}</span>
              <CopyValue
                label="场次编号"
                value={s.id}
                compact
                className="size-6 rounded-md [&_svg]:size-3.5"
                onBlocked={setManual}
              />
            </span>
            <DialogDescription className="sr-only">{liveTitle(s)}</DialogDescription>
          </DialogHeader>
          <DiagnosticReport
            rows={rows}
            pending={gapPending || !!s.recording_validation_state}
            session={s}
            span={hasSpan ? shown : null}
            raw={raw}
            onBlocked={setManual}
          />
        </DialogContent>
      </Dialog>
      <ManualCopy text={manual} close={() => setManual(null)} />
    </>
  );
}

function DiagnosticReport({
  session: s,
  rows,
  pending,
  span,
  raw,
  onBlocked,
}: {
  session: Session;
  rows: string[][];
  pending: boolean;
  span: number | null;
  raw: boolean;
  onBlocked: (text: string) => void;
}) {
  const q = s.recording_quality;
  const gap = q && q.verified_gap_count > 0;
  // 回放索引的待核验标记还涵盖临时分片和延期归档。
  // 缺口扫描的结论单独取自录制质量汇总，避免把已核验结果覆盖为未知。
  const incomplete = pending || q?.incomplete;
  const Icon = gap ? CircleAlert : q && !incomplete ? CircleCheck : Info;
  const result = !q
    ? "暂无缺口核验数据"
    : gap
      ? `已确认 ${q.verified_gap_count} 处缺失 · 共 ${seconds(q.verified_gap_ms)}`
      : q.incomplete
        ? "暂无已确认缺口"
        : "已核验范围内未发现缺口";
  const note = incomplete
    ? gap
      ? "上述缺失已确认。整场直播的漏录总时长仍无法确定。"
      : q && !q.incomplete
        ? "已保存的录像已完成缺口检查。未录到的直播内容无法核对。"
        : "现有记录不足以确认整场直播是否有漏录。"
    : "";
  const run = q ? `${q.runs} 次运行${q.last_protocol ? " · 最近使用 " + q.last_protocol : ""}` : "";
  const spanLabel = raw
    ? "采集跨度"
    : s.recording_state === "RECORDING"
      ? "已确认时间轴跨度"
      : "时间轴跨度";
  const spanValue = span === null ? "" : raw ? "约" + offset(span) : offset(span, true);
  const durationValue = s.recorded_ms > 0 ? offset(s.recorded_ms, true) : "";
  const groups = q
    ? [
        {
          title: "连接与取流",
          icon: Radio,
          rows: [
            ["发现至首份媒体", seconds(q.first_media_ms)],
            ["FLV 候选 DNS 失败", `${q.dns_failed_candidates} 次`],
            ["HLS 卡流", `${q.hls_stalls} 次`],
          ],
        },
        {
          title: "续录与恢复",
          icon: RotateCcw,
          rows: [
            ["最长续录接收间隔", seconds(q.longest_receipt_interval_ms)],
            ["最近一次恢复耗时", seconds(q.last_recovery_ms)],
          ],
        },
      ]
    : [];

  const progress = s.analysis_progress;
  if (progress) {
    const percent = (bps: number | null) =>
      bps === null ? "暂无数据" : (bps / 100).toFixed(2) + "%";
    groups.unshift({
      title: "已登记媒体覆盖率",
      icon: Activity,
      rows: [
        ["音频覆盖", percent(progress.audio_bps)],
        ["转写覆盖", percent(progress.transcript_bps)],
        ["校对覆盖", percent(progress.correction_bps)],
        ["时间轴引用覆盖", percent(progress.timeline_bps)],
      ],
    });
  }

  function report() {
    return [
      `录制诊断 · ${liveTitle(s)} #${s.id}`,
      run,
      result,
      note,
      durationValue && `已录时长 ${durationValue}`,
      spanValue && `${spanLabel} ${spanValue}`,
      ...rows.map((row) => row.join(" ")),
      ...groups.flatMap((group) => group.rows.map((row) => row.join(" "))),
    ]
      .filter(Boolean)
      .join("\n");
  }
  return (
    <>
      <DialogBody
        tabIndex={0}
        aria-label="诊断详情"
        role="region"
        className="space-y-4 p-4 focus-visible:-outline-offset-2 sm:p-5"
      >
        <div className="space-y-3 rounded-lg border bg-surface-muted/60 p-3 sm:p-4">
          <div className="flex items-start gap-2">
            <Icon
              aria-hidden
              className={cn(
                "mt-0.5 size-4 shrink-0",
                gap ? "text-warning" : q && !incomplete ? "text-success" : "text-accent",
              )}
            />
            <div>
              <p className={cn("font-semibold", gap && "text-warning")}>{result}</p>
              {note && <p className="mt-1 text-xs leading-5 text-secondary">{note}</p>}
            </div>
          </div>
          {run && <p className="pl-6 text-xs text-secondary">{run}</p>}
        </div>
        {(durationValue || spanValue) && (
          <dl className="grid grid-cols-1 gap-2 min-[360px]:grid-cols-2">
            {durationValue && (
              <div className="min-w-0 rounded-lg border px-3 py-2">
                <dt className="text-xs text-secondary">已录时长</dt>
                <dd className="mt-1 text-base font-semibold">{durationValue}</dd>
              </div>
            )}
            {spanValue && (
              <div className="min-w-0 rounded-lg border px-3 py-2">
                <dt className="text-xs text-secondary">{spanLabel}</dt>
                <dd className="mt-1 text-base font-semibold">{spanValue}</dd>
              </div>
            )}
          </dl>
        )}
        {rows.length > 0 && (
          <section className="space-y-1">
            <PanelHeading as="h3" icon={ClipboardList}>
              录制结果与核验
            </PanelHeading>
            <dl className="divide-y rounded-lg border px-3">
              {rows.map(([label, value]) => (
                <div
                  key={label}
                  className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 py-2.5"
                >
                  <dt className="shrink-0 text-secondary">{label}</dt>
                  <dd className="min-w-0 break-words font-medium">{value}</dd>
                </div>
              ))}
            </dl>
          </section>
        )}
        {groups.length > 0 && (
          <div className="grid gap-3 sm:grid-cols-2">
            {groups.map(({ title, icon, rows }) => (
              <section key={title} className="min-w-0 rounded-lg border p-3">
                <PanelHeading as="h3" icon={icon} className="mb-1">
                  {title}
                </PanelHeading>
                <dl className="divide-y">
                  {rows.map(([label, value]) => (
                    <div key={label} className="flex flex-wrap justify-between gap-x-3 py-2">
                      <dt className="text-secondary">{label}</dt>
                      <dd className={value === "暂无记录" ? "text-muted" : "font-medium"}>
                        {value}
                      </dd>
                    </div>
                  ))}
                </dl>
              </section>
            ))}
          </div>
        )}
      </DialogBody>
      <DialogFooter className="px-4 py-2">
        <CopyValue
          label="诊断信息"
          value={report}
          showLabel
          onBlocked={onBlocked}
          className="min-h-9 gap-2 px-2 text-sm"
        />
      </DialogFooter>
    </>
  );
}
