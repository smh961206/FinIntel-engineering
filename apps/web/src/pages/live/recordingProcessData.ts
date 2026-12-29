import type { GapPlayer } from "./confirmedGap";
import type { ApiSchemas } from "../../api/client";
import { formatBeijingTime, formatBytes } from "../../lib/utils";
import {
  archiveFailure,
  endedWithRecording,
  recordingStatus,
  sessionStatus,
} from "./sessionPresentation";
import { candidateFailureLabel, reasons, stopErrorLabel } from "./recordingLabels";

type Session = ApiSchemas["LiveSession"];
type Run = ApiSchemas["RecordingRunTrace"];

export type PlaybackEvidence = {
  index?: ApiSchemas["LivePlayback"] | undefined;
  failed?: boolean;
  stale?: boolean;
  seek?: GapPlayer;
};

const archiveLabels = {
  UNKNOWN: "无最终清单记录",
  FINAL: "已登记最终清单",
  PARTIAL: "临时分片待复核",
  PENDING: "归档或核验待完成",
};

interface Event {
  at: string;
  title: string;
  detail: string;
  warning?: boolean;
  extra?: string;
  recovery?: boolean;
}

function abnormalStop(run: Run) {
  return !!run.stop_reason && !["OFFLINE", "STREAM_ENDED", "MANUAL"].includes(run.stop_reason);
}

function recentIssue(runs: Run[]) {
  const run = [...runs]
    .reverse()
    .find((r) => r.candidate_failure || r.stop_error || r.stalled_at || abnormalStop(r));
  if (!run) return "";
  const issue = run.stop_error
    ? stopErrorLabel(run.stop_error)
    : abnormalStop(run) && run.stop_reason
      ? reasons[run.stop_reason]
      : run.stalled_at
        ? "媒体接收停滞"
        : run.candidate_failure
          ? "候选取流失败 · " + candidateFailureLabel(run.candidate_failure)
          : "";
  const next = runs.find(
    (r) =>
      r.run_no > run.run_no &&
      r.first_at &&
      run.ended_at &&
      Date.parse(r.first_at) >= Date.parse(run.ended_at),
  );
  const recovery = next
    ? "第 " + String(next.run_no) + " 次运行已收到媒体"
    : !run.stop_error &&
        !abnormalStop(run) &&
        run.stalled_at &&
        run.recovered_at &&
        Date.parse(run.recovered_at) > Date.parse(run.stalled_at)
      ? "随后重连成功，已收到媒体"
      : "";
  return ["第 " + String(run.run_no) + " 次运行", issue, recovery].filter(Boolean).join(" · ");
}

function events(s: Session) {
  const items: Event[] = [];
  if (s.started_at)
    items.push({ at: s.started_at, title: "平台开播", detail: "平台记录的开播时间" });
  items.push({ at: s.detected_at, title: "轮询发现直播", detail: "首次检测到本场直播" });
  if (s.poll_last_success_at && Date.parse(s.poll_last_success_at) >= Date.parse(s.detected_at))
    items.push({ at: s.poll_last_success_at, title: "最近成功轮询", detail: "本场直播间状态检测" });
  let received = false;
  for (const run of s.recording_runs ?? []) {
    const next = s.recording_runs?.find(
      (r) =>
        r.run_no > run.run_no &&
        r.first_at &&
        run.ended_at &&
        Date.parse(r.first_at) >= Date.parse(run.ended_at),
    );
    const continued =
      next && (abnormalStop(run) || run.stop_error || run.candidate_failure)
        ? " · 第 " + String(next.run_no) + " 次运行已收到媒体"
        : "";
    const label = "第 " + String(run.run_no) + " 次";
    const protocol = run.protocol ? " · " + run.protocol : "";
    const error = run.stop_error && stopErrorLabel(run.stop_error);
    const candidate = run.candidate_failure && candidateFailureLabel(run.candidate_failure);
    const extra = [
      candidate && "取流候选失败 · " + candidate,
      error,
      run.config_change &&
        (run.config_change === "video" ? "视频" : "音频") + "解码配置改变，分段续录",
      run.reused_connection && "已沿用重连线路",
      run.local_wait_ms != null &&
        run.local_wait_ms >= 500 &&
        "本地检查及交付最长等待 " + String(run.local_wait_ms) + " 毫秒",
      run.reconnect_open_ms != null && "重连至打开线路 " + String(run.reconnect_open_ms) + " 毫秒",
    ]
      .filter(Boolean)
      .join(" · ");
    items.push({
      at: run.started_at,
      title: "启动录制",
      detail: label + "运行",
      extra: !run.ended_at ? extra : "",
    });
    if (run.first_at) {
      items.push({
        at: run.first_at,
        title: received ? "续录收到媒体" : "收到首份媒体",
        detail: label + "运行" + protocol,
        recovery: received,
      });
      received = true;
    }
    if (run.stalled_at)
      items.push({
        at: run.stalled_at,
        title: "媒体接收停滞",
        detail:
          label +
          "运行" +
          protocol +
          (run.recovered_at && Date.parse(run.recovered_at) > Date.parse(run.stalled_at)
            ? " · " + formatBeijingTime(run.recovered_at) + " 已恢复收件"
            : next
              ? " · 第 " + String(next.run_no) + " 次运行已收到媒体"
              : ""),
        warning: true,
      });
    if (run.recovered_at)
      items.push({
        at: run.recovered_at,
        title: "重连后收到媒体",
        recovery: true,
        detail: label + "运行" + protocol,
      });
    if (run.last_at && run.last_at !== run.first_at)
      items.push({ at: run.last_at, title: "最近收到媒体", detail: label + "运行" + protocol });
    if (run.ended_at)
      items.push({
        at: run.ended_at,
        title:
          run.stop_error?.stage === "FINALIZE"
            ? "录像封存失败"
            : run.stop_error?.stage === "PUBLISH"
              ? "录像清单发布失败"
              : "本次运行结束",
        detail:
          label + " · " + (run.stop_reason ? reasons[run.stop_reason] : "未记录原因") + continued,
        warning: !!error || abnormalStop(run),
        extra,
      });
    if (run.first_registered_at)
      items.push({
        at: run.first_registered_at,
        title:
          run.archive === "PARTIAL" && run.stop_error && run.mkv_count
            ? "恢复录像登记"
            : "首片录像登记",
        detail:
          label + "运行 · MKV" + (run.mkv_count ? " · 共 " + String(run.mkv_count) + " 片" : ""),
        recovery: !!run.stop_error && run.archive === "PARTIAL" && !!run.mkv_count,
      });
  }
  if (s.ended_at) items.push({ at: s.ended_at, title: "场次结束", detail: "场次记录的结束时间" });
  return items.sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
}

function playbackSummary(s: Session, { index, failed, stale }: PlaybackEvidence) {
  if (failed) return { label: "回放索引读取失败", summary: "回放索引读取失败" };
  if (stale || (index && index.session_id !== s.id))
    return { label: "回放待确认", summary: "回放待确认" };
  if (!index) return { label: "暂无回放索引", summary: "回放待确认" };
  const video = index.items.filter((item) => item.kind === "VIDEO" && item.segment_id).length;
  const unavailable = index.items.filter((item) => item.kind === "UNAVAILABLE").length;
  const label =
    [
      index.live && "有直播回看窗口",
      video && "已索引 " + String(video) + " 段录像",
      unavailable && String(unavailable) + " 段不可用",
    ]
      .filter(Boolean)
      .join(" · ") || (archiveFailure(s) ? "封存失败，尚无可播放片段" : "暂无可播放片段");
  const summary = !video ? "暂无可播放片段" : unavailable ? "部分录像不可用" : "有回放";
  return { label, summary };
}

export function captureHealth(s: Session, stale = false) {
  const run = s.recording_runs?.at(-1);
  if (stale) return { label: "诊断更新失败，以下为上次记录", warning: true };
  if (s.recording_state === "RECORDING" && !s.ended_at) {
    if (s.recording_input_stalled) return { label: "媒体接收停滞，等待恢复", warning: true };
    if (s.recording_lease_valid === false)
      return { label: "录制租约失效，需核对录制器", warning: true };
    const received =
      run &&
      !run.ended_at &&
      [run.first_at, run.last_at, run.recovered_at].filter((t): t is string => !!t).map(Date.parse);
    const last = received && Math.max(...received);
    const now = s.recording_sampled_at && Date.parse(s.recording_sampled_at);
    if (!now || !last || !Number.isFinite(last) || last > now || s.recording_lease_valid !== true)
      return { label: "收件或租约证据待确认", warning: false };
    const age = Math.floor((now - last) / 1000);
    return {
      label:
        "最近收到媒体距采样 " + String(age) + " 秒" + (age > 35 ? "，进度待核对" : " · 租约有效"),
      warning: age > 35,
    };
  }
  if (s.recording_state === "NOT_RECORDED")
    return { label: "尚未启动录制", warning: s.platform_state === "LIVE" && !s.ended_at };
  const state = recordingStatus(s).label;
  return {
    label: state === "UNKNOWN" ? "录制状态待确认" : state,
    warning:
      archiveFailure(s) ||
      ["录像待核查", "录制中断", "录制失败", "需核查权限", "等待自动重试", "等待重连"].includes(
        state,
      ),
  };
}

function inventory(s: Session) {
  const runs = s.recording_runs ?? [];
  const blocked =
    s.recording_cleanup_blocks?.join("。") ||
    (s.session_state !== "CLOSED"
      ? "场次尚未关闭"
      : !runs.length
        ? "缺少逐次录制记录"
        : runs.some((r) => r.retired)
          ? "存在已纳入删除计划的运行，请先核对清理记录"
          : runs.some((r) => !r.ended_at)
            ? "仍有运行未结束"
            : s.recording_validation_state ||
                runs.some((r) => r.archive !== "FINAL" || !r.mkv_count)
              ? "封存或核验记录不完整"
              : "尚未核实转写、读取、导出和恢复依赖是否全部释放");
  const released =
    s.recording_reclaimed_bytes == null ? null : formatBytes(s.recording_reclaimed_bytes);
  const formats = [
    {
      title: "TS 临时分片",
      note: "供直播回看和转写使用。依赖释放、确认能从正式录像重建后优先回收。",
      count: "ts_count",
      bytes: "ts_bytes",
      unit: "片",
    },
    {
      title: "原始输入与分卷",
      note: "用于断流恢复和复核。需证明音视频内容、顺序和时间轴完整，且恢复不再依赖原件。",
      count: "input_parts",
      bytes: "input_bytes",
      unit: "卷",
    },
    {
      title: "MKV 正式录像",
      note: "用于归档和历史回放。默认保留 7 天，锁定或仍被使用的录像继续保留。",
      count: "mkv_count",
      bytes: "mkv_bytes",
      unit: "片",
    },
  ] as const;
  return {
    blocked,
    released,
    formats: formats.map((f) => {
      const rows = runs.map((r) => {
        const bytes = r[f.bytes];
        return {
          archive: archiveLabels[r.archive],
          label: "第 " + String(r.run_no) + " 次运行",
          value:
            [
              r[f.count] != null && String(r[f.count]) + f.unit,
              bytes != null && formatBytes(bytes),
              r.retired && "已纳入删除计划",
            ]
              .filter(Boolean)
              .join(" · ") || "未记录",
        };
      });
      const known = runs.map((r) => r[f.bytes]).filter((n): n is number => n != null);
      const size = known.length
        ? (known.length < runs.length ? "部分记录 " : "") +
          formatBytes(known.reduce((a, b) => a + b, 0))
        : "大小未记录";
      return { ...f, size, rows };
    }),
  };
}

export function processData(s: Session, playback: PlaybackEvidence) {
  const timeline = events(s);
  const files = inventory(s);
  const runs = s.recording_runs ?? [];
  const latest = runs.at(-1);
  const replay = playbackSummary(s, playback);
  const status = endedWithRecording(s)
    ? "已下播 · " + replay.summary
    : [sessionStatus(s).label, recordingStatus(s).label].filter(Boolean).join(" · ");
  const archive = archiveFailure(s)
    ? latest?.mkv_count
      ? "封存异常，已有录像登记"
      : "封存失败，待恢复"
    : latest?.archive === "PARTIAL" && latest.mkv_count && latest.stop_error
      ? "已恢复 " + String(latest.mkv_count) + " 片，临时分片待复核"
      : latest
        ? "第 " + String(latest.run_no) + " 次 · " + archiveLabels[latest.archive]
        : s.recording_validation_state === "PENDING"
          ? "归档或核验待完成"
          : s.recording_validation_state === "PARTIAL"
            ? "临时分片待复核"
            : "暂无逐次封存记录";
  const poll = { LIVE: "直播中", OFFLINE: s.ended_at ? "已下播" : "平台已离线", UNKNOWN: "待确认" }[
    s.platform_state
  ];
  const health = captureHealth(s, playback.stale);
  const stages = [
    [
      "直播间轮询",
      (s.ended_at ? "场次记录 · " : "") +
        poll +
        (s.poll_next_at ? " · 下次计划 " + formatBeijingTime(s.poll_next_at) : ""),
    ],

    ["录像封存", archive],
    ...(s.recording_stop_reason &&
    !["STARTING", "RECORDING", "STOPPING"].includes(s.recording_state)
      ? [
          [
            s.recording_state === "RETRY_WAIT" ? "上次尝试" : "停录原因",
            reasons[s.recording_stop_reason],
          ],
        ]
      : []),

    ["外部上传", "未接入上传服务"],
    ["多格式清理", files.released ? "已回收副本 " + files.released : "受保护 · 未启用自动回收"],
  ];
  const text = [
    status,
    "取流与录制 " + health.label,
    "本地回放 " + replay.label,
    ...stages.map((row) => row.join(" ")),
    ...timeline.map((e) =>
      [formatBeijingTime(e.at, "exact"), e.title, e.detail, e.extra].filter(Boolean).join(" "),
    ),
    ...(files.released ? [] : ["清理保护 " + files.blocked]),
    ...files.formats.flatMap((f) => [
      f.title + " " + f.size,
      ...f.rows.map((r) => r.label + " " + r.value),
    ]),
    ...runs.map((r) => "第 " + String(r.run_no) + " 次 · " + archiveLabels[r.archive]),
  ];
  const noRun =
    s.recording_state === "NOT_RECORDED"
      ? "尚未创建录制。场次检测时间 " + formatBeijingTime(s.detected_at) + " · 平台状态 " + poll
      : "";
  const recent = recentIssue(runs);
  return {
    timeline,
    health,
    files,
    status,
    replay: replay.label,
    receiving: s.recording_state === "RECORDING" && !s.ended_at,
    stages,
    text: [...text, noRun, recent],
    runs,
    noRun,
    recent,
    detected: s.detected_at,
  };
}
