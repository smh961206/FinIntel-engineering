import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useSession } from "../session/SessionProvider";
import { stopRecording } from "../api/recordingStop";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
  DialogTrigger,
  DialogClose,
} from "../components/ui/dialog";
import { useState } from "react";
import { LiveMonitors, type MonitorFilter } from "./LiveMonitors";
import { useLiveMonitors } from "./useLiveMonitors";
import { useSseCoordinator } from "../sse/SseCoordinator";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import { getLive, getPlayback, getTimeline, getTranscript, listLive } from "../api/live";
import { DetailBackLink } from "../components/DetailPageHeader";
import { PageHeader } from "../components/PageHeader";
import { PlatformBadge } from "./creatorUi";
import { EmptyState, ErrorState, LoadingState } from "../components/states";
import { Button } from "../components/ui/button";
import { formatBeijingTime } from "../lib/utils";
import { LiveWorkbench } from "./live/LiveWorkbench";

type Session = ApiSchemas["LiveSession"];
const labels: Record<string, string> = {
  LIVE: "直播中",
  OFFLINE: "未开播",
  UNKNOWN: "未知",
  ACTIVE: "进行中",
  SUSPECT_END: "等待下播确认",
  CLOSED: "已结束",
  FINALIZING: "收尾中",
  INTERRUPTED: "中断",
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

function SessionInfo({
  session: s,
  monitors,
}: {
  session: Session;
  monitors: ReturnType<typeof useLiveMonitors>["data"];
}) {
  const monitor = monitors?.find((m) => m.creator_id === s.creator_id && m.platform === s.platform);
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm text-secondary">
      <PlatformBadge kind={s.platform} compact={false} />
      <div className="mr-auto">
        <div className="break-words font-semibold text-ink">
          {monitor?.name ?? "会话"} #{s.id.slice(0, 8)}
        </div>
        {formatBeijingTime(s.started_at ?? s.detected_at)} {s.started_at ? "开播" : "发现"}
      </div>
      <span>平台 {labels[s.platform_state]}</span>
      <span>会话 {labels[s.session_state] ?? s.session_state}</span>
      {s.recording_state === "NOT_RECORDED" ? (
        <span>未录制</span>
      ) : (
        <span>
          录制 {labels[s.recording_state] ?? s.recording_state} · {Math.floor(s.recorded_ms / 1000)}{" "}
          秒
        </span>
      )}
      <span>AI {labels[s.ai_state] ?? s.ai_state}</span>
      <span>延迟 {s.lag_ms === null ? "未知" : (s.lag_ms / 1000).toFixed(1) + " 秒"}</span>
    </div>
  );
}

function Failure({ name, retry }: { name: string; retry: () => void }) {
  return (
    <div role="alert" className="flex items-center gap-2 text-sm text-danger">
      {name}读取失败
      <Button variant="ghost" size="compact" onClick={retry}>
        重试{name}
      </Button>
    </div>
  );
}

function StopRecording({ session }: { session: Session }) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const stop = useMutation({
    mutationFn: () => stopRecording(session.id, csrfToken),
    onSuccess: () => setOpen(false),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ["live"] });
      void client.invalidateQueries({ queryKey: ["creators"] });
    },
  });
  if (
    session.ended_at ||
    !["STARTING", "RECORDING", "RECONNECT_WAIT", "STOPPING"].includes(session.recording_state)
  )
    return null;
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button className="mt-3" size="compact" disabled={stop.isPending}>
          {stop.isPending ? "正在封存…" : "停止本场录制"}
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-md">
        <DialogTitle>停止本场录制？</DialogTitle>
        <DialogDescription>
          保留已录内容，本场不会自动重新录制。直播监控和作品监控设置不变。
        </DialogDescription>
        {stop.isError && (
          <p role="alert" className="text-sm text-danger">
            {stop.error.message}
          </p>
        )}
        <div className="mt-5 flex justify-end gap-2">
          <DialogClose asChild>
            <Button disabled={stop.isPending}>取消</Button>
          </DialogClose>
          <Button variant="danger" disabled={stop.isPending} onClick={() => stop.mutate()}>
            {stop.isPending ? "正在封存…" : "确认停录"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function Documents({ session }: { session: Session }) {
  const id = session.content_id;
  const playback = useQuery({
    queryKey: ["live", session.id, "playback"],
    queryFn: ({ signal }) => getPlayback(session.id, signal),
    refetchInterval: session.ended_at ? false : 30000,
  });
  const transcript = useInfiniteQuery({
    queryKey: ["documents", id, "transcript"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => getTranscript(id, pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
  });
  const timeline = useQuery({
    queryKey: ["documents", id, "timeline"],
    queryFn: ({ signal }) => getTimeline(id, signal),
  });
  const rows = transcript.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      {transcript.isError && (
        <Failure
          name="逐字稿"
          retry={() =>
            void (transcript.isFetchNextPageError
              ? transcript.fetchNextPage()
              : transcript.refetch())
          }
        />
      )}
      {timeline.isError && <Failure name="时间轴" retry={() => void timeline.refetch()} />}
      {(transcript.isPending || timeline.isPending) && <p role="status">正在读取直播资料…</p>}
      {playback.isError && <Failure name="录像索引" retry={() => void playback.refetch()} />}
      {(transcript.data || timeline.data || playback.data) && (
        <LiveWorkbench
          key={session.id}
          session={session}
          playback={playback.data}
          segments={rows}
          timeline={timeline.data}
          hasMore={transcript.hasNextPage}
          pagination={{
            cursor: transcript.data?.pages.at(-1)?.next_cursor ?? null,
            count: transcript.data?.pages.length ?? 0,
            busy: transcript.isFetching,
            failed: transcript.isError,
            load: () => void transcript.fetchNextPage({ cancelRefetch: false }),
          }}
        />
      )}
      {transcript.hasNextPage && (
        <Button disabled={transcript.isFetching} onClick={() => void transcript.fetchNextPage()}>
          加载更多逐字稿
        </Button>
      )}
    </>
  );
}

function Detail({ id }: { id: string }) {
  const monitors = useLiveMonitors();
  const detail = useQuery({
    queryKey: ["live", "detail", id],
    queryFn: ({ signal }) => getLive(id, signal),
    refetchInterval: (query) => (query.state.data?.session_state === "CLOSED" ? false : 30000),
  });
  return (
    <>
      <DetailBackLink to="/live" />
      <PageHeader description="会话、录制和 AI 处理状态独立更新。" />
      {detail.isPending && <LoadingState />}
      {detail.isError && <Failure name="直播会话" retry={() => void detail.refetch()} />}
      {detail.data && (
        <>
          <div className="surface-panel p-4">
            <SessionInfo session={detail.data} monitors={monitors.data} />
            <StopRecording key={detail.data.id} session={detail.data} />
          </div>
          {detail.data.recording_state === "PERMISSION_REVIEW" && detail.data.recorded_ms === 0 ? (
            <EmptyState
              title="媒体服务器拒绝访问"
              description="本场未录制。请核查直播间的公开播放与录制权限。系统不会自动重试。"
            />
          ) : detail.data.recording_state === "NOT_RECORDED" ? (
            <EmptyState
              title="本场未录制"
              description="仅记录了直播状态，暂无录像、逐字稿或时间轴。"
            />
          ) : (
            <Documents session={detail.data} />
          )}
        </>
      )}
    </>
  );
}

function Directory() {
  const monitors = useLiveMonitors();
  const [monitorFilter, setMonitorFilter] = useState<MonitorFilter>("all");
  const list = useInfiniteQuery({
    queryKey: ["live", "list"],
    refetchInterval: 30000,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listLive(pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
  });
  const rows = list.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <>
      <PageHeader description="后台自动检测开播状态。直播会话按发现时间排列。" />
      <LiveMonitors query={monitors} filter={monitorFilter} setFilter={setMonitorFilter} />
      {list.isPending && <LoadingState />}
      {list.isError && (
        <ErrorState
          description="暂时无法读取会话，请检查服务连接。"
          onRetry={() => void (list.isFetchNextPageError ? list.fetchNextPage() : list.refetch())}
        />
      )}
      {list.isSuccess && !rows.length && (
        <EmptyState title="暂无直播会话" description="发现直播并创建会话后，会在这里显示。" />
      )}
      {rows.map((s) => (
        <Link
          className="surface-panel block p-4 hover:border-accent"
          key={s.id}
          to={"/live/" + s.id}
        >
          <SessionInfo session={s} monitors={monitors.data} />
        </Link>
      ))}
      {list.hasNextPage && (
        <Button disabled={list.isFetching} onClick={() => void list.fetchNextPage()}>
          加载更多会话
        </Button>
      )}
    </>
  );
}

export function LivePage() {
  const { sessionId } = useParams();
  const { status } = useSseCoordinator();
  return (
    <section className="space-y-4">
      {["reconnecting", "unavailable", "resetting"].includes(status) && (
        <p role="status">实时更新中断，已加载内容仍可查看。正在尝试恢复…</p>
      )}
      {sessionId ? <Detail id={sessionId} /> : <Directory />}
    </section>
  );
}
