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
import { StatusBadge } from "../../components/ui/badge";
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
import { Tabs, TabsList, TabsTrigger, TabsContent } from "../../components/ui/tabs";
import { ProcessTimeline, RecordingFiles } from "./RecordingProcess";
import { PollHistory } from "./PollHistory";
import { DiagnosticGaps } from "./DiagnosticGaps";
import type { GapPlayer } from "./confirmedGap";
import { captureHealth, processData, type PlaybackEvidence } from "./recordingProcessData";
import { candidateFailureLabel, reasons, stopErrorLabel } from "./recordingLabels";
import { cn } from "../../lib/utils";
import { offset } from "./playbackTime";
import { recordingInputStalled, showsRecordedDuration } from "./sessionPresentation";
import { stageFailed } from "./stageStatus";
import { liveTitle } from "./sessionTitle";

type Session = ApiSchemas["LiveSession"];

function seconds(ms: number | null | undefined) {
  return ms == null ? "暂无记录" : `${(ms / 1000).toFixed(3)} 秒`;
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

function recordingDiagnosticsError(session: Session) {
  const stopped = !["RECORDING", "STARTING", "STOPPING"].includes(session.recording_state);
  const reason = session.recording_stop_reason;
  return (
    captureHealth(session).warning ||
    (session.recording_quality?.verified_gap_count ?? 0) > 0 ||
    errorRecordingStates.includes(session.recording_state) ||
    !!session.recording_quality?.stop_error ||
    session.recording_validation_state === "PARTIAL" ||
    (stopped && !!reason && errorStopReasons.includes(reason))
  );
}

function recordingDiagnosticsErrorKey(session: Session) {
  return JSON.stringify({
    health: captureHealth(session).warning
      ? [
          session.recording_input_stalled,
          session.recording_lease_valid,
          session.recording_runs?.at(-1)?.stalled_at,
        ]
      : null,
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

type DiagnosticRow = [label: string, value: string, tone?: "success" | "warning"];

function DiagnosticRows({ rows }: { rows: DiagnosticRow[] }) {
  return (
    <dl className="divide-y divide-border">
      {rows.map(([label, value, tone]) => (
        <div
          key={label}
          className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-2 last:pb-0"
        >
          <dt className="text-secondary">{label}</dt>
          <dd
            className={cn(
              "min-w-0 wrap-anywhere",
              value === "暂无记录" ? "text-muted" : "font-medium",
            )}
          >
            {tone ? <StatusBadge tone={tone}>{value}</StatusBadge> : value}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function DiagnosticCard({
  title,
  icon,
  wide,
  children,
}: {
  title: string;
  icon: LucideIcon;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <section
      className={cn(
        "surface-panel min-w-0 p-3 sm:px-4 md:only:col-span-2",
        wide && "md:col-span-2",
      )}
    >
      <PanelHeading as="h3" icon={icon} className="mb-1">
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
  playback = {},
}: {
  session: Session;
  gapPending: boolean;
  defaultOpen?: boolean;
  playback?: PlaybackEvidence;
}) {
  const [manual, setManual] = useState<string | null>(null);
  const [open, setOpen] = useState(defaultOpen);
  // 核验标记在关场、恢复登记后仍可能长期保留，不能据此判断录制正在运行。
  const active = activeRecordingStates.includes(s.recording_state);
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
  const rows: DiagnosticRow[] = [];
  if (s.recording_validation_state === "PARTIAL") {
    rows.push(
      ["正式录像文件", "已独立核验", "success"],
      ["临时直播分片", "部分分片待复核", "warning"],
    );
  } else if (s.recording_validation_state === "PENDING") {
    rows.push(["录像归档与核验", "尚未完成", "warning"]);
  } else if (gapPending) {
    rows.push(["回放索引", "存在待核验的媒体或归档记录"]);
  }
  if (reason && stopped) {
    rows.push([s.recording_state === "RETRY_WAIT" ? "上次尝试" : "停录原因", reasons[reason]]);
    if (stopError || reason === "FAILURE") {
      rows.push(["具体错误", stopError || "历史运行未保存终止异常详情"]);
    }
  }
  if (q?.last_candidate_failure) {
    rows.push(["最后一次取流失败", candidateFailureLabel(q.last_candidate_failure)]);
  }
  if (attempts > 0) rows.push(["累计自动重试", `${attempts} 次`]);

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
  return (
    <>
      <Dialog
        open={open}
        onOpenChange={(open) => {
          setOpen(open);
          if (open && error) {
            rememberRecordingError(s.id, errorKey);
            setSeenError(true);
          }
        }}
      >
        <DialogTrigger asChild>
          <Button
            title="查看录制过程、文件与核验记录"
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
        <DialogContent variant="detail" className="h-[min(760px,90dvh)] text-sm tabular-nums">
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
            onSeek={(request) => {
              if (
                playback.stale ||
                playback.failed ||
                request.sessionId !== s.id ||
                !playback.seek?.(request)
              )
                return false;
              setOpen(false);
              return true;
            }}
            playback={playback}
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

function audioDiagnostics(session: Session) {
  const progress = session.analysis_progress;
  const asr = session.stage_health?.find((row) => row.kind === "live_segment.asr");
  const gaps = progress?.audio_gaps ?? [];
  const missing = progress?.audio_gap_count ?? gaps.length;
  const unverified = progress?.transcript_gap_count ?? progress?.transcript_gaps?.length;
  const rows: DiagnosticRow[] = [];
  if (missing) {
    rows.push(["未登记音频", `${missing} 处`, "warning"]);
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
  if (unverified) rows.push(["已登记但转写待核验", `${unverified} 处`, "warning"]);
  if (asr && stageFailed(asr)) {
    rows.push([
      "转写失败待处理",
      asr.unrecovered_failures ? `${asr.unrecovered_failures} 项` : "请查看 AI 处理进度",
      "warning",
    ]);
  }
  const note = missing
    ? "未登记区间可能与录像缺口重叠，也可能仍有原声。可在 AI 处理进度查看。"
    : "请在 AI 处理进度核对转写任务。";
  return { rows, note };
}

function DiagnosticReport({
  session: s,
  rows,
  pending,
  playback,
  onSeek,
  span,
  raw,
  onBlocked,
}: {
  session: Session;
  rows: DiagnosticRow[];
  pending: boolean;
  playback: PlaybackEvidence;
  onSeek: GapPlayer;
  span: number | null;
  raw: boolean;
  onBlocked: (text: string) => void;
}) {
  const q = s.recording_quality;
  const [tab, setTab] = useState("process");
  const process = processData(s, playback);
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
      : q.incomplete && s.recording_runs?.at(-1)?.stop_error?.stage === "FINALIZE"
        ? "核验未完成，暂无法判断录像完整性"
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
      ? "已录时长可能包含片内缺口，时间轴还包含片段之间的空档。两者之差不能用来推算漏录时长。"
      : "";
  const durationRows = [
    ...(durationValue ? [["已录时长", durationValue]] : []),
    ...(gap && q.video_without_gaps_ms != null
      ? [["扣除片内缺口后", offset(q.video_without_gaps_ms, true)]]
      : []),
    ...(spanValue ? [[spanLabel, spanValue]] : []),
  ];
  const groups: { title: string; icon: LucideIcon; rows: DiagnosticRow[] }[] = q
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

  function rowText([label, value]: DiagnosticRow) {
    return label + " " + value;
  }

  function report() {
    return [
      `录制诊断 · ${liveTitle(s)} #${s.id}`,
      run,
      ...process.text,
      result,
      note,
      ...durationRows.map((row) => row.join(" ")),
      durationNote,
      ...rows.map(rowText),
      ...audio.rows.map(rowText),
      audio.rows.length ? audio.note : "",
      ...groups.flatMap((group) => group.rows.map(rowText)),
    ]
      .filter(Boolean)
      .join("\n");
  }
  return (
    <>
      <Tabs value={tab} onValueChange={setTab} className="flex min-h-0 flex-1 flex-col space-y-0">
        <TabsList
          aria-label="诊断视图"
          className="shrink-0 justify-start border-b border-border px-2 sm:px-4"
        >
          <TabsTrigger className="min-h-10 px-2" value="process">
            录制过程
          </TabsTrigger>
          <TabsTrigger className="min-h-10 px-2" value="files">
            文件与清理
          </TabsTrigger>
          <TabsTrigger className="min-h-10 px-2" value="verify">
            核验详情
          </TabsTrigger>
        </TabsList>
        <DialogBody
          key={tab}
          tabIndex={0}
          aria-label="诊断详情"
          role="region"
          className="space-y-4 p-4 focus-visible:-outline-offset-2 sm:p-5"
        >
          <TabsContent value="process" className="space-y-4">
            <ProcessTimeline
              data={process}
              run={run}
              result={result}
              warning={!!gap}
              duration={
                gap && q.video_without_gaps_ms != null
                  ? "扣除片内缺口后 " + offset(q.video_without_gaps_ms, true)
                  : durationValue
                    ? "已录时长 " + durationValue
                    : ""
              }
              impact={gap ? "缺失部分无法回看，整场漏录总时长仍无法确定。" : note}
            >
              <DiagnosticGaps sessionId={s.id} playback={playback} onSeek={onSeek} known={!!gap} />
              <PollHistory key={s.id} sessionId={s.id} ongoing={!s.ended_at} />
            </ProcessTimeline>
          </TabsContent>
          <TabsContent value="files" className="space-y-4">
            <RecordingFiles data={process} sessionId={s.id} />
          </TabsContent>
          <TabsContent value="verify" className="space-y-4">
            <section className="surface-panel flex flex-wrap items-start justify-between gap-x-4 gap-y-1 px-3 py-3 sm:px-4">
              <div className="flex min-w-0 items-start gap-2">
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
              {run && <p className="pl-6 text-xs leading-5 text-secondary">{run}</p>}
            </section>
            {(durationRows.length > 0 || rows.length > 0 || audio.rows.length > 0) && (
              <div className="grid gap-4 md:grid-cols-2">
                {durationRows.length > 0 && (
                  <DiagnosticCard
                    title="时长"
                    icon={Timer}
                    wide={rows.length > 0 && audio.rows.length > 0}
                  >
                    <dl className="mt-2 grid grid-cols-[repeat(auto-fit,minmax(min(100%,8.5rem),1fr))] gap-3">
                      {durationRows.map(([label, value]) => (
                        <div key={label}>
                          <dt className="text-xs text-secondary">{label}</dt>
                          <dd className="mt-0.5 text-base font-semibold">{value}</dd>
                        </div>
                      ))}
                    </dl>
                    {durationNote && (
                      <p className="mt-2 text-xs leading-5 text-secondary">{durationNote}</p>
                    )}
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
                    <p className="mt-2 text-xs leading-5 text-secondary">{audio.note}</p>
                  </DiagnosticCard>
                )}
              </div>
            )}
            {groups.length > 0 && (
              <div className="grid gap-4 md:grid-cols-2">
                {groups.map(({ title, icon, rows }) => (
                  <DiagnosticCard key={title} title={title} icon={icon}>
                    <DiagnosticRows rows={rows} />
                  </DiagnosticCard>
                ))}
              </div>
            )}
          </TabsContent>
        </DialogBody>
      </Tabs>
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
