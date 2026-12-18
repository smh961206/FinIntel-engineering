import { RecordingNotice } from "./RecordingNotice";
import { useEffect, useState } from "react";
import { ChevronRight, Timer, Radio, Sparkles, Activity, Video } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { Badge } from "../../components/ui/badge";
import { cn, formatBeijingTime } from "../../lib/utils";
import { Avatar, PlatformBadge } from "../creatorUi";
import { offset } from "./playbackTime";

type Session = ApiSchemas["LiveSession"];
const labels: Record<string, string> = {
  NOT_RECORDED: "未录制",
  LIVE: "直播中",
  OFFLINE: "未开播",
  UNKNOWN: "未知",
  ACTIVE: "进行中",
  SUSPECT_END: "等待下播确认",
  CLOSED: "已结束",
  FINALIZING: "收尾中",
  INTERRUPTED: "已停止跟踪",
  STARTING: "启动中",
  RECORDING: "录制中",
  RECONNECT_WAIT: "等待重连",
  STOPPING: "封存中",
  STOPPED: "已停止",
  FAILED: "失败",
  PERMISSION_REVIEW: "需核查权限",
  RUNNING: "处理中",
  SUCCESS: "已完成",
};

export function SessionBadge({ state }: { state: string }) {
  return (
    <Badge
      className={cn(
        state === "ACTIVE" && "border-success/20 bg-success/10 text-success",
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
      <span className="text-xs font-normal tabular-nums text-muted" title={s.id}>
        #{s.id.slice(0, 8)}
      </span>
    </span>
  );
}

export function SessionTimes({
  session: s,
  detail = false,
}: {
  session: Session;
  detail?: boolean;
}) {
  const time = s.started_at ?? s.detected_at;
  return (
    <div className="flex flex-wrap gap-x-3 text-xs tabular-nums text-secondary">
      <time dateTime={time}>
        {s.started_at ? "开播" : "发现"} {formatBeijingTime(time)}
      </time>
      {detail && s.ended_at && (
        <time dateTime={s.ended_at}>
          {s.session_state === "INTERRUPTED" ? "停止跟踪" : "结束"} {formatBeijingTime(s.ended_at)}
        </time>
      )}
    </div>
  );
}

function RecordingClock({ estimate, confirmed }: { estimate: number; confirmed: number }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => {
      setSeconds((value) => value + 1);
    }, 1000);
    const stop = window.setTimeout(() => window.clearInterval(timer), 11000);
    return () => {
      window.clearInterval(timer);
      window.clearTimeout(stop);
    };
  }, []);
  const value = Math.min(confirmed + 35000, estimate + Math.min(seconds, 10) * 1000);
  return (
    <span title={"录制中按经过时间估算，最多领先已确认时长 35 秒。已确认 " + offset(confirmed)}>
      {offset(value)}
    </span>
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
    recording === "RECORDING" && estimate != null ? (
      <RecordingClock key={String(estimate)} estimate={estimate} confirmed={s.recorded_ms} />
    ) : (
      offset(s.recorded_ms)
    );
  const recordingClass = cn(
    recording === "RECORDING" && "text-accent",
    ["FAILED", "PERMISSION_REVIEW", "RECONNECT_WAIT"].includes(recording) && "text-warning",
  );
  const lag = s.lag_ms === null ? "未知" : (s.lag_ms / 1000).toFixed(1) + " 秒";

  if (detail) {
    const ended = !!s.ended_at || s.session_state === "CLOSED";
    const metrics = [
      {
        label: "平台",
        value: labels[s.platform_state],
        icon: Radio,
        color: s.platform_state === "LIVE" ? "text-success" : "",
      },
      { label: "录制", value: labels[recording] ?? recording, icon: Video, color: recordingClass },
      { label: "已录时长", value: recorded ? duration : "—", icon: Timer },
      {
        label: "AI 处理",
        value: s.ai_state === "UNKNOWN" ? "—" : (labels[s.ai_state] ?? s.ai_state),
        icon: Sparkles,
      },
      ...(ended ? [] : [{ label: "延迟", value: lag, icon: Activity }]),
    ];
    return (
      <>
        <dl
          className={cn(
            "grid gap-x-2 gap-y-3 @[30rem]:divide-x @[30rem]:divide-border @[30rem]:[&>div:not(:first-child)]:pl-4",
            ended ? "grid-cols-2 @[30rem]:grid-cols-4" : "grid-cols-3 @[30rem]:grid-cols-5",
          )}
        >
          {metrics.map(({ label, value, icon: Icon, color }) => (
            <div key={label} className="space-y-1 text-xs text-muted">
              <dt className="flex items-center gap-1">
                <Icon aria-hidden className="size-3.5" />
                {label}
              </dt>
              <dd
                className={cn("block break-words text-sm font-medium tabular-nums text-ink", color)}
              >
                {value}
              </dd>
            </div>
          ))}
        </dl>
        <RecordingNotice session={s} detail />
      </>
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
        <span className={cn("font-medium", recordingClass)}>
          {recording === "STOPPED" ? "录制已停止" : (labels[recording] ?? recording)}
        </span>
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
