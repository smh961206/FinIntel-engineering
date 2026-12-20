import { RecordingNotice } from "./RecordingNotice";
import { LiveHint } from "./LiveHint";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "../../components/ui/dialog";
import { Activity, ChevronRight, Clock3, Timer } from "lucide-react";
import { Link } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import { StatusBadge, type StatusTone } from "../../components/ui/badge";
import { cn } from "../../lib/utils";
import { Avatar, PlatformBadge } from "../creatorUi";
import { offset } from "./playbackTime";
import { liveSourceName, liveTitle } from "./sessionTitle";
import {
  recordingInputStalled,
  sessionStatus,
  showsRecordingStatus,
  showsRecordedDuration,
  sessionTimes,
  sessionAINotices,
} from "./sessionPresentation";

type Session = ApiSchemas["LiveSession"];
function sessionBadgeTone(state: string): StatusTone {
  if (state === "ACTIVE" || state === "LIVE") return "success";
  if (["UNKNOWN", "SUSPECT_END", "INTERRUPTED"].includes(state)) return "warning";
  return "neutral";
}

const columns =
  "@[48rem]:grid-cols-[minmax(14rem,1.45fr)_minmax(9rem,0.85fr)_minmax(13rem,1.2fr)_minmax(5rem,0.5fr)_1rem] items-center gap-x-3 gap-y-1.5";

export function SessionColumns() {
  return (
    <div
      aria-hidden
      className={cn(
        "hidden bg-surface-muted/60 px-4 py-2 text-xs text-secondary @[48rem]:grid",
        columns,
      )}
    >
      <span>直播场次 / 平台</span>
      <span>状态 / AI</span>
      <span>起止时间</span>
      <span>已录时长</span>
    </div>
  );
}

type IdentityProps = { session: Session; name: string | undefined };

export function SessionAvatar({ session: s, name, large }: IdentityProps & { large?: boolean }) {
  // 不能用当前监控账号补齐旧场次头像，同平台可能已经换绑。
  const account = s.avatar_account_id
    ? { id: s.avatar_account_id, creator_id: s.creator_id, platform: s.platform }
    : null;
  return (
    <Avatar
      large={large ?? false}
      creator={{
        id: s.creator_id,
        name: s.platform_nickname || s.creator_name || name || "直播场次",
        active: account !== null,
      }}
      accounts={account ? [account] : undefined}
    />
  );
}

function SessionIdentity({ session: s, name }: IdentityProps) {
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-1.5">
      <span className="truncate text-xs text-secondary" title={name}>
        {name ?? "直播场次"}
      </span>
      <span className="inline-flex shrink-0 [&_svg]:size-4">
        <PlatformBadge kind={s.platform} />
      </span>
    </span>
  );
}

export function SessionStatusBadge({
  session: s,
  inLink = false,
}: {
  session: Session;
  inLink?: boolean;
}) {
  const { state, label } = sessionStatus(s);
  if (showsRecordingStatus(s)) {
    return (
      <RecordingNotice
        session={s}
        detail={!inLink}
        badge={{
          sessionLabel: label,
          sessionTone: sessionBadgeTone(state),
        }}
      />
    );
  }
  return label === null ? null : <StatusBadge tone={sessionBadgeTone(state)}>{label}</StatusBadge>;
}

function SessionTimes({ session: s, detail = false }: { session: Session; detail?: boolean }) {
  const { time, start, end, endLabel, startKind, interrupted, range } = sessionTimes(s);
  const rangeLabel = `${startKind} ${range}${end && interrupted ? " 停止跟踪" : ""}`;
  if (detail) {
    const endKind = interrupted ? "停止跟踪" : "确认结束";
    return (
      <span className="inline-flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs tabular-nums text-secondary">
        <span className="inline-flex items-center gap-1 whitespace-nowrap">
          <Clock3 aria-hidden className="size-3.5 shrink-0 text-muted" />
          <span className="text-muted">{startKind}</span>
          <time dateTime={time} title={`${startKind} ${start}`}>
            {start}
          </time>
        </span>
        {s.ended_at && end && (
          <>
            <span aria-hidden className="text-muted">
              →
            </span>
            <span className="inline-flex items-center gap-1 whitespace-nowrap">
              <span className="text-muted">{endKind}</span>
              <time dateTime={s.ended_at} title={`${endKind} ${end}`}>
                {endLabel}
              </time>
            </span>
          </>
        )}
      </span>
    );
  }
  return (
    <span
      className={cn(
        "min-w-0 items-center gap-y-0.5 text-xs tabular-nums text-secondary",
        "flex flex-nowrap overflow-x-auto whitespace-nowrap [scrollbar-width:none]",
      )}
      title={rangeLabel}
    >
      <time dateTime={time} title={`${startKind} ${start}`} className="shrink-0">
        {start}
      </time>
      {s.ended_at && end && (
        <time
          dateTime={s.ended_at}
          title={`${interrupted ? "停止跟踪" : "确认结束"} ${end}`}
          className="shrink-0 whitespace-nowrap"
        >
          <span className="mx-1"> - </span>
          {endLabel}
        </time>
      )}
    </span>
  );
}

const MAX_LEAD = 35000;
const ESTIMATE_WINDOW = 10000;

function useRecordingDuration(estimate: number | null, confirmed: number) {
  const initial = Math.max(confirmed, Math.min(estimate ?? confirmed, confirmed + MAX_LEAD));
  const [shown, setShown] = useState(initial);
  const clock = useRef({ value: initial, sample: null as number | null, sampledAt: 0, next: 0 });

  useEffect(() => {
    const state = clock.current;
    const now = performance.now();
    // 已确认时间是服务端事实，页面从后台或其他标签返回时不能继续从旧值逐秒追赶。
    const floor = Math.max(state.value, confirmed);
    if (floor !== state.value) {
      state.value = floor;
      setShown(floor);
    }
    // 轮询保留下一秒的截止时间。首片到达、失联恢复都从已显示值继续。
    if (!state.next || now - state.next >= 1000) state.next = now + 1000;
    if (state.sample !== estimate) {
      state.sample = estimate;
      state.sampledAt = now;
    }
    const expires = state.sampledAt + ESTIMATE_WINDOW;
    // 暂无新样本时只向已确认时长靠拢，不能在确认一批时直接跳秒。
    const limit =
      estimate === null ? confirmed : Math.min(confirmed + MAX_LEAD, estimate + ESTIMATE_WINDOW);
    let timer: number;
    function schedule() {
      if (state.value >= limit || (state.value >= confirmed && state.next > expires)) return;
      timer = window.setTimeout(
        () => {
          const time = performance.now();
          if (state.value >= confirmed && time >= expires + 1000) return;
          state.value = Math.min(state.value + 1000, limit);
          setShown(state.value);
          // 批量确认可能领先墙钟数秒。每次只走一秒，微调节拍以消化偏差。
          const target =
            estimate === null
              ? confirmed
              : initial + Math.min(ESTIMATE_WINDOW, time - state.sampledAt);
          const correction = Math.max(-100, Math.min(100, (state.value - target) / 20));
          state.next = time + 1000 + correction;
          schedule();
        },
        Math.max(0, state.next - performance.now()),
      );
    }
    schedule();
    return () => window.clearTimeout(timer);
  }, [estimate, confirmed, initial]);

  return shown;
}

function RecordingClockValue({
  estimate,
  confirmed,
}: {
  estimate: number | null;
  confirmed: number;
}) {
  const shown = useRecordingDuration(estimate, confirmed);
  return (
    <>
      {shown !== confirmed && (
        <span aria-hidden className="mr-0.5 text-secondary">
          约
        </span>
      )}
      <span>{offset(shown)}</span>
    </>
  );
}

function RecordingClock({ session, detail }: { session: Session; detail: boolean }) {
  const stalled = recordingInputStalled(session);
  const confirmed = session.recorded_ms;
  const estimate = session.recording_estimate_ms ?? null;
  return (
    <LiveHint
      inLink={!detail}
      className="underline decoration-muted/60 decoration-dotted underline-offset-4 hover:text-accent"
      description={
        <>
          <span className="block font-medium text-ink">已确认 {offset(confirmed, true)}</span>
          已录时长不含续录间隔。
          {stalled
            ? "媒体接收停滞，已暂停估算。"
            : estimate === null
              ? "等待下一批录制分片确认。"
              : "尾片时长按秒估算，最多领先 35 秒。"}
        </>
      }
    >
      {/* 停滞时只卸载估算时钟，保留说明和键盘焦点。恢复时从新样本开始。 */}
      {stalled ? (
        <span>{offset(confirmed)}</span>
      ) : (
        <RecordingClockValue estimate={estimate} confirmed={confirmed} />
      )}
    </LiveHint>
  );
}

function RecordingDiagnostics({ session: s }: { session: Session }) {
  const q = s.recording_quality;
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
  if (!hasSpan && !q) return null;
  const label = s.recording_state === "RECORDING" ? "已确认时间轴跨度" : "时间轴跨度";
  return (
    <>
      {q && q.verified_gap_count > 0 && (
        <span className="text-warning">录像有 {q.verified_gap_count} 处缺失</span>
      )}
      <Dialog>
        <DialogTrigger className="inline-flex items-center gap-1 rounded py-1 hover:text-accent">
          <Activity aria-hidden className="size-3.5" />
          录制诊断
        </DialogTrigger>
        <DialogContent className="max-h-[80dvh] overflow-y-auto text-sm tabular-nums">
          <DialogTitle>录制诊断</DialogTitle>
          <DialogDescription>
            {liveTitle(s)} · #{s.id.slice(0, 8)}
          </DialogDescription>
          {hasSpan && (
            <div className="mt-4 space-y-1">
              <p className="flex flex-wrap justify-between gap-x-2">
                <span>{raw ? "采集跨度" : label}</span>
                <span>{raw ? "约" + offset(shown) : offset(shown, true)}</span>
              </p>
              <p className="text-xs text-secondary">
                {raw
                  ? "原始输入已采集的时间跨度，可能包含续录间隔，尚待核验。"
                  : `已确认的时间轴跨度包括续录间隔。已录时长 ${offset(s.recorded_ms, true)} 不含这些间隔，无法据此判断实际漏录时长。`}
              </p>
            </div>
          )}
          {q && <RecordingQuality quality={q} />}
        </DialogContent>
      </Dialog>
    </>
  );
}

function RecordingQuality({ quality: q }: { quality: ApiSchemas["RecordingQuality"] }) {
  const seconds = (ms: number | null) =>
    ms === null ? "暂无记录" : `${(ms / 1000).toFixed(3)} 秒`;
  return (
    <div className="mt-4 text-secondary">
      <p className="font-medium text-ink">
        {q.runs} 次运行{q.last_protocol && ` · 最近使用 ${q.last_protocol}`}
      </p>
      <dl className="mt-1 grid grid-cols-[repeat(auto-fit,minmax(min(100%,13rem),1fr))] gap-x-4 gap-y-1 rounded-md border p-2">
        {[
          ["发现至首份媒体", seconds(q.first_media_ms)],
          ["FLV 候选 DNS 失败", `${q.dns_failed_candidates} 次`],
          ["HLS 卡流", `${q.hls_stalls} 次`],
          ["最长续录接收间隔", seconds(q.longest_receipt_interval_ms)],
          ["最近一次恢复耗时", seconds(q.last_recovery_ms)],
          [
            "已核验双轨缺口",
            q.incomplete && !q.verified_gap_count
              ? "暂无已确认缺口"
              : `${q.verified_gap_count} 处 · ${seconds(q.verified_gap_ms)}`,
          ],
        ].map(([label, value]) => (
          <div key={label} className="flex flex-wrap justify-between gap-x-2">
            <dt>{label}</dt>
            <dd className="text-ink">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-2 text-xs">
        接收间隔不能用于推算漏录时长。
        {q.incomplete && "部分媒体或续录边界缺少核验证据，整场缺失时长未知。"}
      </p>
    </div>
  );
}

export function SessionInfo({
  session: s,
  name,
  detail = false,
}: {
  session: Session;
  name: string | undefined;
  detail?: boolean;
}) {
  // elapsed 是时间轴跨度，不能拿它补缺失的媒体估值。核验延期时单列原始采集跨度。
  const pending = s.recording_validation_state === "PENDING";
  const duration =
    s.recording_state === "RECORDING" && !pending ? (
      <RecordingClock key={`${s.id}/${s.reconnect_attempt ?? 0}`} session={s} detail={detail} />
    ) : pending && s.recorded_ms === 0 ? (
      "待核验"
    ) : (
      <span title={offset(s.recorded_ms, true)}>{offset(s.recorded_ms)}</span>
    );
  const showDuration = showsRecordedDuration(s);
  const ai = sessionAINotices(s).map(({ text, warning }) => (
    <span key={text} className={warning ? "text-warning" : undefined}>
      {text}
    </span>
  ));

  if (detail) {
    return (
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs leading-5 tabular-nums text-secondary @max-[21rem]:gap-x-1.5">
        <SessionIdentity session={s} name={name} />
        <SessionTimes session={s} detail />
        {showDuration && (
          <span className="inline-flex items-center gap-1 whitespace-nowrap">
            <Timer aria-hidden className="size-3.5 shrink-0 text-muted" />
            <span className="text-muted">已录时长</span>
            {duration}
          </span>
        )}
        {ai}
        <RecordingDiagnostics key={s.id} session={s} />
      </div>
    );
  }
  return (
    <SessionGrid
      identity={
        <>
          <SessionAvatar session={s} name={name} />
          <div className="min-w-0 flex-1 space-y-1">
            <div className="flex min-w-0 flex-nowrap items-center gap-x-2">
              <div
                className="min-w-0 truncate font-semibold text-ink group-hover:text-accent"
                title={liveTitle(s)}
              >
                {liveTitle(s)}
              </div>
              <span className="shrink-0 text-xs font-normal tabular-nums text-muted" title={s.id}>
                #{s.id.slice(0, 8)}
              </span>
            </div>
            <SessionIdentity session={s} name={name} />
          </div>
        </>
      }
      status={
        <>
          <SessionStatusBadge session={s} inLink />
          {ai}
        </>
      }
      time={<SessionTimes session={s} />}
      duration={showDuration ? duration : "—"}
    />
  );
}

function SessionGrid({
  identity,
  status,
  time,
  duration,
}: {
  identity: ReactNode;
  status: ReactNode;
  time: ReactNode;
  duration: ReactNode;
}) {
  return (
    <div className={cn("relative grid grid-cols-[minmax(0,1fr)_auto]", columns)}>
      <div className="flex min-w-0 items-center gap-2.5 @max-[48rem]:col-span-full @max-[48rem]:pr-5">
        {identity}
      </div>
      <div className="flex min-w-0 flex-col items-start gap-1 text-xs text-secondary @max-[48rem]:row-start-3">
        {status}
      </div>
      <div className="min-w-0 @max-[48rem]:col-span-full @max-[48rem]:row-start-2">{time}</div>
      <div className="whitespace-nowrap text-xs tabular-nums text-secondary @max-[48rem]:row-start-3 @max-[48rem]:text-right">
        <span className="@[48rem]:sr-only">已录 </span>
        {duration}
      </div>
      <ChevronRight
        aria-hidden
        className="size-4 text-muted group-hover:text-accent @max-[48rem]:absolute @max-[48rem]:right-0 @max-[48rem]:top-3"
      />
    </div>
  );
}

const recordLinkClass =
  "group block px-4 py-3.5 text-sm transition-colors hover:bg-surface-muted/60 focus-visible:bg-accent-soft focus-visible:-outline-offset-2";

export function SessionRecordRow({ session }: { session: Session }) {
  return (
    <Link to={"/live/" + session.id} id={"live-row-" + session.id} className={recordLinkClass}>
      <SessionInfo session={session} name={liveSourceName(session)} />
    </Link>
  );
}

export function LiveMonitorRecordRow({ monitor }: { monitor: ApiSchemas["LiveMonitor"] }) {
  const name = liveSourceName(monitor);
  return (
    <Link to="/live" className={recordLinkClass}>
      <SessionGrid
        identity={
          <>
            <Avatar
              creator={{
                id: monitor.creator_id,
                name: monitor.platform_nickname || monitor.name,
                active: true,
              }}
              accounts={[
                {
                  id: monitor.account_id,
                  creator_id: monitor.creator_id,
                  platform: monitor.platform,
                },
              ]}
            />
            <div className="min-w-0 flex-1 space-y-1">
              <div className="flex min-w-0 items-center gap-1.5">
                <span
                  className="truncate font-semibold text-ink group-hover:text-accent"
                  title={name}
                >
                  {name}
                </span>
                <span className="inline-flex shrink-0 [&_svg]:size-4">
                  <PlatformBadge kind={monitor.platform} />
                </span>
              </div>
              <div className="text-xs text-muted">暂无场次</div>
            </div>
          </>
        }
        status={<StatusBadge tone="success">直播中</StatusBadge>}
        time={<span className="text-xs text-secondary">—</span>}
        duration="—"
      />
    </Link>
  );
}
