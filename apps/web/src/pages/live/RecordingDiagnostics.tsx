import {
  Activity,
  CircleAlert,
  CircleCheck,
  ClipboardList,
  Info,
  Radio,
  RotateCcw,
  Timer,
  type LucideIcon,
} from "lucide-react";
import { PanelHeading } from "../../components/PanelHeader";
import { useEffect, useState, type ReactNode } from "react";
import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { Button } from "../../components/ui/button";
import { Spinner } from "../../components/ui/skeleton";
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
import { cn, formatBeijingTime } from "../../lib/utils";
import { offset } from "./playbackTime";
import { recordingInputStalled, showsRecordedDuration } from "./sessionPresentation";
import { stageFailed } from "./stageStatus";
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
    OperationalError: "数据库操作失败",
    RecordingDatabaseBusy: "数据库持续繁忙，录制状态写入未完成",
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

const activeRecordingStates = ["STARTING", "RECORDING", "STOPPING", "RETRY_WAIT", "RECONNECT_WAIT"];
const errorRecordingStates = ["FAILED", "INTERRUPTED", "PERMISSION_REVIEW"];
const errorStopReasons = [
  "NETWORK",
  "TIMEOUT",
  "STATUS_STALE",
  "AUTH_UNKNOWN",
  "AUTH_BLOCKED",
  "TARGET_CHANGED",
  "PERMISSION_DENIED",
  "PRECHECK",
  "STORAGE",
  "FAILURE",
];

function recordingDiagnosticsActive(session: Session, gapPending: boolean) {
  return (
    activeRecordingStates.includes(session.recording_state) ||
    session.recording_validation_state === "PENDING" ||
    gapPending
  );
}

function recordingDiagnosticsError(session: Session) {
  const stopped = !["RECORDING", "STARTING", "STOPPING"].includes(session.recording_state);
  const reason = session.recording_stop_reason;
  return (
    (session.recording_quality?.verified_gap_count ?? 0) > 0 ||
    errorRecordingStates.includes(session.recording_state) ||
    !!session.recording_quality?.stop_error ||
    session.recording_validation_state === "PARTIAL" ||
    (stopped && !!reason && errorStopReasons.includes(reason))
  );
}

function recordingDiagnosticsErrorKey(session: Session) {
  return JSON.stringify({
    gaps: session.recording_quality?.verified_gap_count ?? 0,
    gapMs: session.recording_quality?.verified_gap_ms ?? 0,
    state: session.recording_state,
    reason: session.recording_stop_reason ?? null,
    validation: session.recording_validation_state ?? null,
    stopError: session.recording_quality?.stop_error ?? null,
    candidate: session.recording_quality?.last_candidate_failure ?? null,
  });
}

function seenRecordingError(sessionId: string, key: string) {
  try {
    return sessionStorage.getItem("live-diagnostics-seen:" + sessionId) === key;
  } catch {
    return false;
  }
}

function rememberRecordingError(sessionId: string, key: string) {
  try {
    sessionStorage.setItem("live-diagnostics-seen:" + sessionId, key);
  } catch {
    /* 隐私模式仍允许当次关闭提示点 */
  }
}

function DiagnosticRows({ rows }: { rows: string[][] }) {
  return (
    <dl className="divide-y divide-border">
      {rows.map(([label, value]) => (
        <div
          key={label}
          className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 py-2.5"
        >
          <dt className="shrink-0 text-secondary">{label}</dt>
          <dd
            className={cn(
              "min-w-0 break-words text-right",
              value === "暂无记录" ? "text-muted" : "font-medium",
            )}
          >
            {value}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function DiagnosticCard({
  title,
  icon,
  children,
}: {
  title: string;
  icon: LucideIcon;
  children: ReactNode;
}) {
  return (
    <section className="surface-panel min-w-0 px-3 sm:px-4">
      <PanelHeading as="h3" icon={icon} className="pt-3 sm:pt-4">
        {title}
      </PanelHeading>
      {children}
    </section>
  );
}

export function RecordingDiagnostics({
  session: s,
  gapPending,
  defaultOpen = false,
}: {
  session: Session;
  gapPending: boolean;
  defaultOpen?: boolean;
}) {
  const [manual, setManual] = useState<string | null>(null);
  const active = recordingDiagnosticsActive(s, gapPending);
  const error = recordingDiagnosticsError(s);
  const errorKey = recordingDiagnosticsErrorKey(s);
  const [seenError, setSeenError] = useState(() => seenRecordingError(s.id, errorKey));
  useEffect(() => {
    setSeenError(seenRecordingError(s.id, errorKey));
  }, [s.id, errorKey]);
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
  const noReport = !hasSpan && !q && !rows.length;
  const noRun = s.recording_state === "NOT_RECORDED";
  if (noReport && !noRun && !defaultOpen) return null;
  return (
    <>
      <Dialog
        defaultOpen={defaultOpen}
        onOpenChange={(open) => {
          if (open && error) {
            rememberRecordingError(s.id, errorKey);
            setSeenError(true);
          }
        }}
      >
        <DialogTrigger asChild>
          <Button
            title={active ? "本场录制或核验进行中，查看录制诊断" : "查看录制核验与取流记录"}
            aria-label="录制诊断"
            className="relative @max-[36rem]:size-8 @max-[36rem]:px-0"
          >
            {active ? (
              <>
                <Activity aria-hidden className="@max-[36rem]:hidden" />
                <span data-testid="diagnostics-active">
                  <Spinner className="text-accent" />
                </span>
              </>
            ) : (
              <Activity aria-hidden />
            )}
            <span className="@max-[36rem]:sr-only">录制诊断</span>
            {error && !seenError && (
              <span
                aria-hidden
                className="size-1.5 rounded-full bg-danger @max-[36rem]:absolute @max-[36rem]:top-1 @max-[36rem]:right-1"
                data-testid="diagnostics-error"
              />
            )}
          </Button>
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
          {noReport ? (
            <DialogBody className="space-y-2">
              <h3 className="font-medium">{noRun ? "尚未创建录制" : "暂无录制核验记录"}</h3>
              <p className="text-secondary">场次检测时间 {formatBeijingTime(s.detected_at)}</p>
              <p className="text-secondary">
                平台状态{" "}
                {{ LIVE: "直播中", OFFLINE: "未开播", UNKNOWN: "待确认" }[s.platform_state]}
              </p>
              {noRun && <p className="text-muted">本场暂无取流、重试或停录记录。</p>}
            </DialogBody>
          ) : (
            <DiagnosticReport
              rows={rows}
              pending={gapPending || !!s.recording_validation_state}
              session={s}
              span={hasSpan ? shown : null}
              raw={raw}
              onBlocked={setManual}
            />
          )}
        </DialogContent>
      </Dialog>
      <ManualCopy text={manual} close={() => setManual(null)} />
    </>
  );
}

function audioDiagnostics(session: Session) {
  const progress = session.analysis_progress;
  const asr = session.stage_health?.find((row) => row.kind === "live_segment.asr");
  const gaps = progress?.audio_gaps ?? [];
  const missing = progress?.audio_gap_count ?? gaps.length;
  const unverified = progress?.transcript_gap_count ?? progress?.transcript_gaps?.length;
  const rows: string[][] = [];
  if (missing) {
    rows.push(["未登记音频", `${missing} 处`]);
    const longest = gaps.reduce<(typeof gaps)[number] | undefined>(
      (best, gap) =>
        !best || gap.end_ms - gap.start_ms > best.end_ms - best.start_ms ? gap : best,
      undefined,
    );
    if (longest) {
      rows.push([
        gaps.length < missing ? "已列区间中最长" : "最长区间",
        `${offset(longest.start_ms, true)}–${offset(longest.end_ms, true)}`,
      ]);
    }
  }
  if (unverified) rows.push(["已登记但转写待核验", `${unverified} 处`]);
  if (asr && stageFailed(asr)) {
    rows.push([
      "转写失败待处理",
      asr.unrecovered_failures ? `${asr.unrecovered_failures} 项` : "请查看 AI 处理进度",
    ]);
  }
  const note = missing
    ? "音频按转写分片登记。未登记区间可能和录像缺口重叠，也可能仍有原声。可在 AI 处理进度查看区间。"
    : "请在 AI 处理进度核对转写任务。";
  return { rows, note };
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
  const audio = audioDiagnostics(s);
  // 回放索引的待核验标记还涵盖临时分片和延期归档。
  // 缺口扫描的结论单独取自录制质量汇总，避免把已核验结果覆盖为未知。
  const incomplete = pending || q?.incomplete;
  const Icon = gap ? CircleAlert : q && !incomplete ? CircleCheck : Info;
  const recordingResult = !q
    ? "暂无缺口核验数据"
    : gap
      ? `已确认 ${q.verified_gap_count} 处缺失 · 共 ${seconds(q.verified_gap_ms)}`
      : q.incomplete
        ? "暂无已确认缺口"
        : "已核验范围内未发现缺口";
  const result = q && audio.rows.length ? "录像双轨 · " + recordingResult : recordingResult;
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
  const durationNote =
    !raw && span !== null && s.recorded_ms > 0 && (gap || span > s.recorded_ms)
      ? "已录时长按登记录像片段累计，可能包含片内缺口。播放器时间轴还包含片段之间的空档。两者之差不能用来推算整场漏录时长。"
      : "";
  const durationRows = [
    ...(durationValue ? [["已录时长", durationValue]] : []),
    ...(gap && q.video_without_gaps_ms != null
      ? [["扣除片内缺口后", offset(q.video_without_gaps_ms, true)]]
      : []),
    ...(spanValue ? [[spanLabel, spanValue]] : []),
  ];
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

  function report() {
    return [
      `录制诊断 · ${liveTitle(s)} #${s.id}`,
      run,
      result,
      note,
      ...durationRows.map((row) => row.join(" ")),
      durationNote,
      ...rows.map((row) => row.join(" ")),
      ...audio.rows.map((row) => row.join(" ")),
      audio.rows.length ? audio.note : "",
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
        <section className="surface-panel space-y-2 p-3 sm:p-4">
          <div className="flex items-start gap-2">
            <Icon
              aria-hidden
              className={cn(
                "mt-0.5 size-4 shrink-0",
                gap ? "text-warning" : q && !incomplete ? "text-success" : "text-accent",
              )}
            />
            <div>
              <p className={cn("text-sm font-semibold", gap && "text-warning")}>{result}</p>
              {note && <p className="mt-1 text-xs leading-5 text-secondary">{note}</p>}
            </div>
          </div>
          {run && <p className="pl-6 text-xs text-secondary">{run}</p>}
        </section>
        {durationRows.length > 0 && (
          <DiagnosticCard title="时长" icon={Timer}>
            {durationRows.length === 2 ? (
              <dl className="grid grid-cols-1 gap-3 py-3 min-[360px]:grid-cols-2">
                {durationRows.map(([label, value]) => (
                  <div key={label} className="min-w-0">
                    <dt className="text-xs text-secondary">{label}</dt>
                    <dd className="mt-1 text-base font-semibold">{value}</dd>
                  </div>
                ))}
              </dl>
            ) : (
              <DiagnosticRows rows={durationRows} />
            )}
            {durationNote && <p className="text-xs leading-5 text-secondary">{durationNote}</p>}
          </DiagnosticCard>
        )}
        {rows.length > 0 && (
          <DiagnosticCard title="录制结果与核验" icon={ClipboardList}>
            <DiagnosticRows rows={rows} />
          </DiagnosticCard>
        )}
        {audio.rows.length > 0 && (
          <DiagnosticCard title="音频登记与转写" icon={Activity}>
            <DiagnosticRows rows={audio.rows} />
            <p className="pb-3 text-xs leading-5 text-secondary">{audio.note}</p>
          </DiagnosticCard>
        )}
        {groups.length > 0 && (
          <div className="grid gap-4 sm:grid-cols-2">
            {groups.map(({ title, icon, rows }) => (
              <DiagnosticCard key={title} title={title} icon={icon}>
                <DiagnosticRows rows={rows} />
              </DiagnosticCard>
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
