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
import { isProblemError } from "../api/client";
import { DetailNotFound } from "../components/DetailNotFound";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { PageHeader } from "../components/PageHeader";
import { ChevronRight, History, Search, X, Square, WifiOff, CircleAlert } from "lucide-react";
import { PanelHeader } from "../components/PanelHeader";
import { Input } from "../components/ui/input";
import { platform } from "./creatorConfig";
import { SessionInfo, SessionBadge } from "./live/SessionInfo";
import { EmptyState, ErrorState, LoadingState } from "../components/states";
import { Button } from "../components/ui/button";

import { LiveWorkbench } from "./live/LiveWorkbench";

type Session = ApiSchemas["LiveSession"];
function Failure({ name, retry }: { name: string; retry: () => void }) {
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-2 rounded-lg bg-danger/5 px-3 py-2 text-sm text-danger"
    >
      <CircleAlert aria-hidden className="size-4" />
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
        <Button size="compact" disabled={stop.isPending}>
          <Square aria-hidden className="text-danger" />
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
    refetchInterval: ({ state }) =>
      state.data?.session_state === "CLOSED" ||
      (isProblemError(state.error) && state.error.status === 404)
        ? false
        : 30000,
  });
  if (isProblemError(detail.error) && detail.error.status === 404)
    return <DetailNotFound backTo="/live" />;
  const session = detail.data;
  const name = monitors.data?.find(
    (m) => m.creator_id === session?.creator_id && m.platform === session.platform,
  )?.name;
  return (
    <>
      <DetailPageHeader
        backTo="/live"
        title="直播详情"
        status={session && <SessionBadge state={session.session_state} />}
        actions={session && <StopRecording key={session.id} session={session} />}
      />
      {detail.isPending && <LoadingState />}
      {detail.isError && <Failure name="直播会话" retry={() => void detail.refetch()} />}
      {detail.data && (
        <>
          <div className="@container surface-panel p-4">
            <SessionInfo session={detail.data} name={name} detail />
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

const sessionFilters = [
  ["all", "全部"],
  ["ACTIVE", "进行中"],
  ["CLOSED", "已结束"],
  ["recorded", "已录制"],
] as const;
type Filters = {
  monitor: MonitorFilter;
  state: (typeof sessionFilters)[number][0];
  search: string;
};
const initial: Filters = { monitor: "all", state: "all", search: "" };

function Directory({ value, update }: { value: Filters; update: (value: Filters) => void }) {
  const monitors = useLiveMonitors();

  const list = useInfiniteQuery({
    queryKey: ["live", "list"],
    refetchInterval: 30000,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listLive(pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
  });
  const names = new Map(monitors.data?.map((m) => [m.creator_id + m.platform, m.name]));
  const rows = list.data?.pages.flatMap((page) => page.items) ?? [];
  const query = value.search.trim().toLowerCase();
  const matches = rows.filter((s) => {
    if (
      value.state === "recorded"
        ? s.recorded_ms <= 0
        : value.state !== "all" && s.session_state !== value.state
    )
      return false;
    return (
      !query ||
      [names.get(s.creator_id + s.platform), platform[s.platform], s.platform, s.id].some((text) =>
        text?.toLowerCase().includes(query),
      )
    );
  });
  const clearSearch = () => update({ ...value, search: "" });
  return (
    <>
      <PageHeader description="查看监控账号的开播状态，按发现时间浏览直播记录。" />
      <LiveMonitors
        query={monitors}
        filter={value.monitor}
        setFilter={(monitor) => update({ ...value, monitor })}
      />
      <section aria-label="直播记录" className="@container surface-panel">
        <PanelHeader
          icon={History}
          title="直播记录"
          filterLabel="筛选直播记录"
          options={sessionFilters}
          value={value.state}
          onChange={(state) => update({ ...value, state })}
          summary={
            <div className="relative w-full @[30rem]:w-64">
              <Search aria-hidden className="absolute left-3 top-2.5 size-4 text-muted" />
              <Input
                aria-label="搜索直播记录"
                placeholder="搜索博主、平台或场次 ID"
                value={value.search}
                className="px-9"
                onChange={(event) => update({ ...value, search: event.target.value })}
                onKeyDown={(event) => {
                  if (event.key === "Escape") clearSearch();
                }}
              />
              {value.search && (
                <Button
                  size="iconCompact"
                  variant="ghost"
                  aria-label="清空直播搜索"
                  className="absolute right-1 top-0.5"
                  onClick={clearSearch}
                >
                  <X aria-hidden />
                </Button>
              )}
            </div>
          }
        />
        {list.isPending && <LoadingState label="正在读取直播记录" />}
        {list.isError && (
          <ErrorState
            description="暂时无法读取会话，请检查服务连接。"
            onRetry={() => void (list.isFetchNextPageError ? list.fetchNextPage() : list.refetch())}
          />
        )}
        {list.isSuccess && !rows.length && (
          <EmptyState title="暂无直播会话" description="发现直播并创建会话后，会在这里显示。" />
        )}
        {list.isSuccess && rows.length > 0 && !matches.length && (
          <EmptyState
            title="已加载的记录中没有匹配结果"
            description={
              list.hasNextPage ? "可以加载更多记录或更改筛选条件。" : "请尝试其他关键词或筛选条件。"
            }
            action={
              <Button size="compact" onClick={() => update({ ...initial, monitor: value.monitor })}>
                清除筛选
              </Button>
            }
          />
        )}
        <div className="mt-3 divide-y divide-border">
          {matches.map((s) => (
            <Link
              key={s.id}
              to={"/live/" + s.id}
              className="group flex items-center gap-2 px-4 py-4 text-sm transition-colors hover:bg-surface-muted/60 focus-visible:bg-surface-muted"
            >
              <SessionInfo session={s} name={names.get(s.creator_id + s.platform)} />
              <ChevronRight
                aria-hidden
                className="size-4 shrink-0 text-muted group-hover:text-accent"
              />
            </Link>
          ))}
        </div>
        {rows.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-3 text-xs text-secondary">
            <span role="status">
              已加载 {rows.length} 场
              {matches.length !== rows.length && <>，匹配 {matches.length} 场</>}
            </span>
            {list.hasNextPage && !list.isFetchNextPageError && (
              <Button
                size="compact"
                disabled={list.isFetching}
                onClick={() => void list.fetchNextPage()}
              >
                {list.isFetchingNextPage ? "正在加载…" : "加载更多会话"}
              </Button>
            )}
          </div>
        )}
      </section>
    </>
  );
}

export function LivePage() {
  const { sessionId } = useParams();
  const [filters, setFilters] = useState(initial);
  const { status } = useSseCoordinator();
  return (
    <section className="space-y-4">
      {["reconnecting", "unavailable", "resetting"].includes(status) && (
        <p
          role="status"
          className="flex items-center gap-2 rounded-lg bg-warning/10 px-3 py-2 text-sm text-warning"
        >
          <WifiOff aria-hidden className="size-4 shrink-0" />
          实时更新中断，已加载内容仍可查看。正在尝试恢复…
        </p>
      )}
      {sessionId ? <Detail id={sessionId} /> : <Directory value={filters} update={setFilters} />}
    </section>
  );
}
