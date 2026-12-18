import { RecordingNotice } from "./RecordingNotice";
import { LiveHint } from "./LiveHint";
import { useEffect, useRef, useState } from "react";
import { ChevronRight } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { Badge } from "../../components/ui/badge";
import { cn, formatBeijingTime } from "../../lib/utils";
import { Avatar, PlatformBadge } from "../creatorUi";
import { offset } from "./playbackTime";

type Session = ApiSchemas["LiveSession"];
const labels: Record<string, string> = {
  LIVE: "直播中",
  OFFLINE: "未开播",
  UNKNOWN: "未知",
  ACTIVE: "进行中",
  SUSPECT_END: "等待下播确认",
  CLOSED: "已结束",
  FINALIZING: "收尾中",
  INTERRUPTED: "已停止跟踪",
  FAILED: "失败",
  RUNNING: "处理中",
  PENDING: "等待生成",
  WAITING: "等待生成",
  QUEUED: "排队中",
  PROCESSING: "处理中",
  PARTIAL_SUCCESS: "部分完成",
  SUCCESS: "已完成",
};

function SessionBadge({ state }: { state: string }) {
  return (
    <Badge
      className={cn(
        (state === "ACTIVE" || state === "LIVE") && "border-success/20 bg-success/10 text-success",
        ["SUSPECT_END", "INTERRUPTED"].includes(state) &&
          "border-warning/20 bg-warning/10 text-warning",
      )}
    >
      {labels[state] ?? state}
    </Badge>
  );
}

const columns =
  "grid-cols-[minmax(0,2.2fr)_minmax(6.5rem,1fr)_minmax(7rem,1fr)_minmax(5.5rem,0.8fr)_1rem] items-center gap-3";

export function SessionColumns() {
  return (
    <div
      aria-hidden
      className={cn(
        "hidden bg-surface-muted/60 px-4 py-2 text-xs text-secondary @[40rem]:grid",
        columns,
      )}
    >
      <span>博主 / 场次</span>
      <span>会话 / 平台</span>
      <span>录制</span>
      <span>AI 处理</span>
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
      creator={{ id: s.creator_id, name: name ?? "直播场次", active: account !== null }}
      accounts={account ? [account] : undefined}
    />
  );
}

export function SessionIdentity({
  session: s,
  name,
  detail = false,
}: IdentityProps & { detail?: boolean }) {
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
      <span className="inline-flex min-w-0 max-w-full items-center gap-1.5">
        <span className="truncate font-semibold text-ink group-hover:text-accent" title={name}>
          {name ?? "直播场次"}
        </span>
        <span className={cn("inline-flex shrink-0 [&_svg]:size-4", detail && "@sm:[&_svg]:size-5")}>
          <PlatformBadge kind={s.platform} />
        </span>
      </span>
      {!detail && (
        <span className="text-xs font-normal tabular-nums text-muted" title={s.id}>
          #{s.id.slice(0, 8)}
        </span>
      )}
    </span>
  );
}

export function DetailBadge({ session: s }: { session: Session }) {
  const state =
    s.session_state === "ACTIVE" && !s.ended_at && s.platform_state === "LIVE"
      ? "LIVE"
      : s.session_state;
  return state === "UNKNOWN" ? null : <SessionBadge state={state} />;
}

function SessionTimes({ session: s, detail = false }: { session: Session; detail?: boolean }) {
  const time = s.started_at ?? s.detected_at;
  const start = formatBeijingTime(time);
  if (!detail)
    return (
      <div className="text-xs tabular-nums text-secondary">
        <time dateTime={time}>
          {s.started_at ? "开播" : "发现"} {start}
        </time>
      </div>
    );
  const end = s.ended_at ? formatBeijingTime(s.ended_at) : null;
  const range = !!s.started_at && !!end && s.session_state !== "INTERRUPTED";
  const sameDay = start.slice(0, 10) === end?.slice(0, 10);
  const crossYear = end !== null && start.slice(0, 4) !== end.slice(0, 4);
  const dateStart = crossYear ? 0 : 5;
  const startLabel = start.slice(dateStart, -3);
  const endLabel = end?.slice(sameDay ? 11 : dateStart, -3);
  return (
    <span className="inline-flex flex-wrap items-center gap-x-1">
      <time dateTime={time} title={start} className="whitespace-nowrap">
        {startLabel}
        {!range && (s.started_at ? " 开播" : " 发现")}
      </time>
      {s.ended_at && end && (
        <time dateTime={s.ended_at} title={end} className="whitespace-nowrap">
          {range ? "– " : s.session_state === "INTERRUPTED" ? "停止跟踪 " : "结束 "}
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
    if (estimate === null) {
      state.sample = null;
      state.value = Math.max(state.value, confirmed);
      setShown(state.value);
      return;
    }

    // 保留下一秒的截止时间。只有首次加载或长时间挂起后才重新对时。
    if (!state.next || now - state.next > ESTIMATE_WINDOW) {
      state.next = now + 1000;
      state.value = Math.max(state.value, initial);
      setShown(state.value);
    }
    if (state.sample !== estimate) {
      state.sample = estimate;
      state.sampledAt = now;
    }
    const expires = state.sampledAt + ESTIMATE_WINDOW;
    const limit = Math.min(confirmed + MAX_LEAD, estimate + ESTIMATE_WINDOW);
    let timer: number;
    function schedule() {
      if (state.value >= limit || state.next > expires) return;
      timer = window.setTimeout(
        () => {
          const time = performance.now();
          if (time >= expires + 1000) return;
          state.value = Math.min(state.value + 1000, limit);
          setShown(state.value);
          // 批量确认可能领先墙钟数秒。每次只走一秒，微调节拍以消化偏差。
          const target = initial + (time - state.sampledAt);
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

function RecordingClock({
  estimate,
  confirmed,
  detail,
}: {
  estimate: number | null;
  confirmed: number;
  detail: boolean;
}) {
  const shown = useRecordingDuration(estimate, confirmed);
  const approximate = shown !== confirmed;
  return (
    <LiveHint
      inLink={!detail}
      className="underline decoration-muted/60 decoration-dotted underline-offset-4 hover:text-accent"
      description={
        <>
          <span className="block font-medium text-ink">已确认 {offset(confirmed)}</span>
          {estimate === null ? "等待下一批录制分片确认。" : "时长按秒估算，最多领先 35 秒。"}
        </>
      }
    >
      {approximate && (
        <span aria-hidden className="mr-0.5 text-secondary">
          约
        </span>
      )}
      <span>{offset(shown)}</span>
    </LiveHint>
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
  const recording = s.recording_state;
  const recorded = recording !== "NOT_RECORDED";
  const estimate = s.recording_estimate_ms;
  const duration =
    recording === "RECORDING" ? (
      <RecordingClock
        key={s.id}
        estimate={estimate ?? null}
        confirmed={s.recorded_ms}
        detail={detail}
      />
    ) : (
      offset(s.recorded_ms)
    );
  const lag = s.lag_ms === null ? "未知" : (s.lag_ms / 1000).toFixed(1) + " 秒";

  if (detail) {
    const ended = !!s.ended_at || s.session_state === "CLOSED";
    const stoppedNormally =
      recording === "STOPPED" &&
      (!s.recording_stop_reason || ["STREAM_ENDED", "OFFLINE"].includes(s.recording_stop_reason));
    const showNotice =
      recording !== "UNKNOWN" && !(ended && (stoppedNormally || recording === "NOT_RECORDED"));
    const showDuration = recorded && (s.recorded_ms > 0 || recording === "RECORDING");
    const failed = ["FAILED", "PARTIAL_SUCCESS"].includes(s.ai_state);
    const processing = ["RUNNING", "PROCESSING"].includes(s.ai_state);
    return (
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs leading-5 tabular-nums text-secondary @max-[21rem]:gap-x-1.5">
        <SessionTimes session={s} detail />
        {(showNotice || showDuration) && (
          <span className="inline-flex flex-wrap items-center gap-x-1.5">
            {showNotice && <RecordingNotice session={s} detail />}
            {showDuration && (
              <span className="whitespace-nowrap">
                {recording !== "RECORDING" && "已录 "}
                <span>{duration}</span>
              </span>
            )}
          </span>
        )}
        {(processing || failed) && (
          <span className={failed ? "text-warning" : undefined}>
            AI {s.ai_state === "FAILED" ? "处理失败" : labels[s.ai_state]}
          </span>
        )}
        {!ended && s.lag_ms !== null && s.lag_ms > 90000 && (
          <span className="text-warning">AI 延迟 {lag}</span>
        )}
      </div>
    );
  }
  return (
    <div
      className={cn(
        "relative grid",
        columns,
        "@max-[40rem]:grid-cols-[minmax(6rem,1.1fr)_minmax(4.5rem,1fr)_minmax(0,1fr)] @max-[40rem]:gap-x-1",
      )}
    >
      <div className="flex min-w-0 items-center gap-2.5 @max-[40rem]:col-span-full @max-[40rem]:pr-5">
        <SessionAvatar session={s} name={name} />
        <div className="min-w-0 space-y-1">
          <SessionIdentity session={s} name={name} />
          <SessionTimes session={s} />
        </div>
      </div>
      <div className="flex flex-col items-start gap-1 text-xs text-secondary">
        <SessionBadge state={s.session_state} />
        <span>平台 {labels[s.platform_state]}</span>
      </div>
      <div className="flex flex-col gap-1 text-xs">
        <RecordingNotice session={s} />
        {recorded && (
          <span className="tabular-nums text-secondary">
            <span className="sr-only">已录 </span>
            {duration}
          </span>
        )}
      </div>
      <div className="flex flex-col gap-1 text-xs text-secondary">
        <span>
          <span className="@[40rem]:sr-only">AI </span>
          {labels[s.ai_state] ?? s.ai_state}
        </span>
        <span>延迟 {lag}</span>
      </div>
      <ChevronRight
        aria-hidden
        className="size-4 text-muted group-hover:text-accent @max-[40rem]:absolute @max-[40rem]:right-0 @max-[40rem]:top-3"
      />
    </div>
  );
}
