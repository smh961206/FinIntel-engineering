import { useInfiniteQuery, useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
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
import { createPortal } from "react-dom";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { LiveMonitors, type MonitorFilter } from "./LiveMonitors";
import { useLiveMonitors } from "./useLiveMonitors";
import { useSseCoordinator } from "../sse/SseCoordinator";
import { Link, useParams } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import {
  getLive,
  getPlayback,
  getTimeline,
  getTranscript,
  listLive,
  liveDetailInterval,
} from "../api/live";
import { isProblemError } from "../api/client";
import { DeleteRecord } from "../components/DeleteRecord";
import { DetailNotFound } from "../components/DetailNotFound";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { PageHeader } from "../components/PageHeader";
import { History, Search, X, Square, WifiOff } from "lucide-react";
import { PanelHeader } from "../components/PanelHeader";
import { Input } from "../components/ui/input";
import { platform } from "./creatorConfig";
import {
  SessionAvatar,
  SessionIdentity,
  SessionTimes,
  SessionInfo,
  SessionBadge,
  SessionColumns,
} from "./live/SessionInfo";
import { RowSkeletons, DetailSkeleton } from "../components/Loading";
import { RefreshLine } from "../components/ui/skeleton";
import { EmptyState } from "../components/states";
import { Button } from "../components/ui/button";

import { cn } from "../lib/utils";
import { ReadFailure } from "./live/ReadFailure";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { LiveWorkbench } from "./live/LiveWorkbench";

type Session = ApiSchemas["LiveSession"];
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
    (session.recording_stop_reason === "MANUAL" &&
      ["RECONNECT_WAIT", "STOPPING"].includes(session.recording_state)) ||
    !["STARTING", "RECORDING", "RECONNECT_WAIT", "STOPPING"].includes(session.recording_state)
  )
    return null;
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button
          size="compact"
          title="停止本场录制"
          className="@max-[32rem]:size-8 @max-[32rem]:px-0"
          loading={stop.isPending}
          loadingLabel="封存中"
        >
          <Square aria-hidden className="text-danger" />
          <span className="@max-[32rem]:sr-only">停止本场录制</span>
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
          <Button
            variant="danger"
            loading={stop.isPending}
            loadingLabel="封存中"
            onClick={() => stop.mutate()}
          >
            确认停录
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function LiveConnection() {
  const { status } = useSseCoordinator();
  const offline = ["connecting", "reconnecting", "unavailable", "resetting"].includes(status);
  return offline ? <ConnectionDetail /> : null;
}

function ConnectionDetail() {
  const [delayed, setDelayed] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setDelayed(true), 8000);
    return () => window.clearTimeout(timer);
  }, []);
  const slot = delayed && document.getElementById("connection-detail");
  if (!slot) return null;
  return createPortal(
    <span
      role="status"
      className="fixed bottom-11 left-3 z-30 flex max-w-[calc(100vw-1.5rem)] items-center gap-2 rounded-lg border border-border bg-surface p-2 text-xs whitespace-normal text-warning shadow-md"
    >
      <WifiOff aria-hidden className="size-4 shrink-0" />
      实时更新中断，当前数据可能已过期。请检查本地服务和网络连接。
      <button
        aria-label="收起连接说明"
        className="rounded p-1 hover:bg-surface-muted"
        onClick={() => setDelayed(false)}
      >
        <X className="size-4" />
      </button>
    </span>,
    slot,
  );
}

function Documents({ session }: { session: Session }) {
  const id = session.content_id;
  const processing = ["PENDING", "RUNNING"].includes(session.ai_state);
  const wasProcessing = useRef(processing);
  const client = useQueryClient();
  useEffect(() => {
    if (wasProcessing.current && !processing)
      void client.invalidateQueries({ queryKey: ["documents", id] });
    wasProcessing.current = processing;
  }, [client, id, processing]);
  const playback = useQuery({
    queryKey: ["live", session.id, "playback"],
    queryFn: ({ signal }) => getPlayback(session.id, signal),
    refetchInterval: session.ended_at
      ? false
      : session.recording_state === "RECORDING"
        ? 5000
        : 30000,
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
    refetchInterval: ({ state }) =>
      state.data === null && (!session.ended_at || processing) ? 30000 : false,
  });
  const rows = useMemo(
    () => transcript.data?.pages.flatMap((p) => p.items) ?? [],
    [transcript.data],
  );
  const cursor = transcript.data?.pages.at(-1)?.next_cursor ?? null;
  const repeated = cursor !== null && transcript.data?.pageParams.includes(cursor);
  const transcriptFailed = transcript.isError || !!repeated;
  return (
    <LiveWorkbench
      failures={{
        transcript: transcriptFailed && (
          <ReadFailure
            name="逐字稿"
            retrying={transcript.isFetching}
            stale={transcript.isRefetchError}
            {...(repeated
              ? { message: "逐字稿分页重复，请重新读取" }
              : transcript.isFetchNextPageError
                ? { message: "后续分片加载失败" }
                : {})}
            retry={() =>
              void (transcript.isFetchNextPageError
                ? transcript.fetchNextPage()
                : transcript.refetch())
            }
          />
        ),
        timeline: timeline.isError && (
          <ReadFailure
            name="时间轴"
            stale={timeline.isRefetchError}
            retrying={timeline.isFetching}
            retry={() => void timeline.refetch()}
          />
        ),
        playback: playback.isError && (
          <ReadFailure
            name="录像索引"
            stale={playback.isRefetchError}
            retrying={playback.isFetching}
            retry={() => void playback.refetch()}
          />
        ),
      }}
      nextPageFailed={transcript.isFetchNextPageError || !!repeated}
      key={session.id}
      session={session}
      playback={playback.data}
      segments={rows}
      timeline={timeline.data}
      hasMore={transcript.hasNextPage}
      loading={{
        transcript: transcript.isPending,
        timeline: timeline.isPending,
        playback: playback.isPending,
      }}
      pagination={{
        cursor,
        count: transcript.data?.pages.length ?? 0,
        busy: transcript.isFetching,
        loadingMore: transcript.isFetchingNextPage,
        failed: transcriptFailed,
        load: () => void transcript.fetchNextPage({ cancelRefetch: false }),
      }}
    />
  );
}

function Detail({ id }: { id: string }) {
  const [deleted, setDeleted] = useState(false);
  return deleted ? (
    <DetailNotFound backTo="/live" deleted />
  ) : (
    <LiveRecord id={id} onDeleted={() => setDeleted(true)} />
  );
}
function LiveRecord({ id, onDeleted }: { id: string; onDeleted: () => void }) {
  const [manual, setManual] = useState<string | null>(null);
  const monitors = useLiveMonitors();
  const detail = useQuery({
    queryKey: ["live", "detail", id],
    queryFn: ({ signal }) => getLive(id, signal),
    refetchInterval: ({ state }) =>
      isProblemError(state.error) && state.error.status === 404
        ? false
        : liveDetailInterval(state.data),
  });
  if (isProblemError(detail.error) && detail.error.status === 404)
    return <DetailNotFound backTo="/live" />;
  const session = detail.data;
  const name =
    session?.creator_name ??
    monitors.data?.find(
      (m) => m.creator_id === session?.creator_id && m.platform === session.platform,
    )?.name;
  return (
    <>
      <ManualCopy text={manual} close={() => setManual(null)} />
      <DetailPageHeader
        backTo="/live"
        title={session ? <SessionIdentity session={session} name={name} detail /> : "直播详情"}
        compact
        edit={
          session && <CopyValue compact onBlocked={setManual} label="场次编号" value={session.id} />
        }
        avatar={session && <SessionAvatar session={session} name={name} large />}
        status={session && <SessionBadge state={session.session_state} />}
        actions={
          session && (
            <>
              <StopRecording key={session.id} session={session} />
              <DeleteRecord
                kind="live"
                id={session.id}
                name={(name ?? "直播场次") + " · " + platform[session.platform]}
                revision={session.revision}
                disabled={detail.isError}
                blocker={
                  session.session_state !== "CLOSED" && session.session_state !== "INTERRUPTED"
                    ? "本场直播尚未结束，请在直播结束后再删除。"
                    : session.delete_blocker
                }
                onDeleted={onDeleted}
              />
            </>
          )
        }
      >
        {session && <SessionTimes session={session} detail />}
      </DetailPageHeader>
      {detail.isPending && <DetailSkeleton layout="live" label="正在读取直播详情" />}
      {(detail.data || detail.isError) && (
        <section
          aria-label="直播会话"
          className="@container relative space-y-1.5 border-b border-border pb-2"
        >
          <RefreshLine active={detail.isRefetching} />
          {detail.isError && (
            <ReadFailure
              name="直播会话"
              stale={detail.isRefetchError}
              retrying={detail.isFetching}
              retry={() => void detail.refetch()}
            />
          )}
          {!detail.isError && !detail.data.ended_at && detail.data.session_state !== "CLOSED" && (
            <LiveConnection />
          )}
          {detail.data && <SessionInfo session={detail.data} name={name} detail />}
        </section>
      )}
      {detail.data && (
        <>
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

type Scope = Pick<ApiSchemas["LiveMonitor"], "creator_id" | "name" | "platform">;

function sameSource(scope: Scope | null, row: Pick<Session, "creator_id" | "platform">) {
  return scope?.creator_id === row.creator_id && scope.platform === row.platform;
}

const sessionFilters = [
  ["all", "全部"],
  ["ACTIVE", "进行中"],
  ["CLOSED", "已结束"],
  ["recorded", "已录制"],
] as const;
type Filters = {
  monitor: MonitorFilter;
  scope: Scope | null;
  collapsed: boolean;
  state: (typeof sessionFilters)[number][0];
  search: string;
};
const initial: Filters = {
  scope: null,
  collapsed: false,
  monitor: "all",
  state: "all",
  search: "",
};

function Directory({ value, update }: { value: Filters; update: (value: Filters) => void }) {
  const monitors = useLiveMonitors();

  const list = useInfiniteQuery({
    queryKey: ["live", "list"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listLive(pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
    refetchInterval: ({ state }) =>
      state.data?.pages.some((page) =>
        page.items.some((item) => item.recording_state === "RECORDING"),
      )
        ? 10000
        : 30000,
  });
  const names = new Map(monitors.data?.map((m) => [m.creator_id + m.platform, m.name]));
  const nameFor = (s: Session) => s.creator_name ?? names.get(s.creator_id + s.platform);
  const byId = new Map<string, Session>();
  for (const page of list.data?.pages ?? []) {
    for (const row of page.items) {
      const existing = byId.get(row.id);
      if (!existing || existing.revision < row.revision) byId.set(row.id, row);
    }
  }
  const rows = [...byId.values()];
  const records = useRef<HTMLElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const reset = () => update({ ...value, scope: null, state: "all", search: "" });
  const choose = ({ creator_id, platform, name }: Scope) => {
    const scope = { creator_id, platform, name };
    update({ ...value, scope: sameSource(value.scope, scope) ? null : scope });
    records.current?.focus({ preventScroll: true });
    records.current?.scrollIntoView({ block: "start" });
  };
  const query = value.search.trim().toLowerCase();
  const matches = rows.filter((s) => {
    if (value.scope && !sameSource(value.scope, s)) return false;
    if (
      value.state === "recorded"
        ? s.recorded_ms <= 0
        : value.state !== "all" && s.session_state !== value.state
    )
      return false;
    return (
      !query ||
      [nameFor(s), platform[s.platform], s.platform, "#" + s.id].some((text) =>
        text?.toLowerCase().includes(query),
      )
    );
  });
  const clearSearch = () => {
    update({ ...value, search: "" });
    search.current?.focus();
  };
  return (
    <>
      <PageHeader description="点「场次」按博主和平台查看直播记录。" />
      <LiveConnection />
      <div className="@container">
        <div
          className={cn(
            "grid grid-cols-1 items-start gap-4",
            !value.collapsed && "@[61rem]:grid-cols-[minmax(19rem,27%)_minmax(0,1fr)]",
          )}
        >
          <LiveMonitors
            query={monitors}
            filter={value.monitor}
            records={{ selected: (m) => sameSource(value.scope, m), choose }}
            collapsed={value.collapsed}
            toggle={() => update({ ...value, collapsed: !value.collapsed })}
            setFilter={(monitor) => update({ ...value, monitor })}
          />
          <section
            ref={records}
            tabIndex={-1}
            aria-label="直播记录"
            className="@container surface-panel relative min-w-0 scroll-mt-4"
          >
            <RefreshLine active={list.isRefetching} />
            <PanelHeader
              icon={History}
              title="直播记录"
              filterLabel="筛选直播记录"
              options={sessionFilters}
              value={value.state}
              onChange={(state) => update({ ...value, state })}
              summary={
                list.data && (
                  <span role="status" className="text-xs text-secondary">
                    已加载 {rows.length} 场
                    {matches.length !== rows.length && <>，匹配 {matches.length} 场</>}
                  </span>
                )
              }
              tools={
                <div className="relative w-full @[32rem]:w-60">
                  <Search aria-hidden className="absolute left-3 top-2 size-4 text-muted" />
                  <Input
                    ref={search}
                    aria-label="搜索直播记录"
                    placeholder="搜索博主、平台或场次 ID"
                    value={value.search}
                    className="h-8 px-9"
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
                      className="absolute right-1 top-0"
                      onClick={clearSearch}
                    >
                      <X aria-hidden />
                    </Button>
                  )}
                </div>
              }
            />
            {value.scope && (
              <div className="mx-4 mt-3 flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-md bg-accent-soft px-2.5 py-1 text-xs font-medium text-accent hover:bg-accent/15"
                  aria-label="移除博主和平台筛选"
                  onClick={() => update({ ...value, scope: null })}
                >
                  <span className="truncate">{value.scope.name}</span>
                  <span className="shrink-0">· {platform[value.scope.platform]}</span>
                  <X aria-hidden className="size-3.5 shrink-0" />
                </button>
              </div>
            )}
            {list.isPending && (
              <div className="mt-3 divide-y divide-border border-t border-border">
                <SessionColumns />
                <RowSkeletons label="正在读取直播记录" layout="live" />
              </div>
            )}
            {list.isError && !list.isFetchNextPageError && (
              <div className="border-t border-border p-4">
                <ReadFailure
                  name="直播记录"
                  stale={list.isRefetchError}
                  retrying={list.isFetching}
                  retry={() => void list.refetch()}
                />
              </div>
            )}
            {list.isSuccess && !rows.length && (
              <EmptyState title="暂无直播会话" description="发现直播并创建会话后，会在这里显示。" />
            )}
            {list.isSuccess && rows.length > 0 && !matches.length && (
              <EmptyState
                title="已加载的记录中没有匹配结果"
                description={
                  list.hasNextPage
                    ? "可以加载更多记录或更改筛选条件。"
                    : "请尝试其他关键词或筛选条件。"
                }
                action={
                  <Button size="compact" onClick={reset}>
                    清除筛选
                  </Button>
                }
              />
            )}
            {matches.length > 0 && (
              <div className="mt-3 divide-y divide-border border-t border-border">
                <SessionColumns />
                {matches.map((s) => (
                  <Link
                    key={s.id}
                    to={"/live/" + s.id}
                    id={"live-row-" + s.id}
                    className="group block px-4 py-3.5 text-sm transition-colors hover:bg-surface-muted/60 focus-visible:bg-accent-soft focus-visible:-outline-offset-2"
                  >
                    <SessionInfo session={s} name={nameFor(s)} />
                  </Link>
                ))}
              </div>
            )}
            {list.isFetchNextPageError && (
              <div className="p-3">
                <ReadFailure
                  name="更多直播记录"
                  message="更多直播记录加载失败"
                  retrying={list.isFetching}
                  retry={() => void list.fetchNextPage()}
                />
              </div>
            )}
            {list.hasNextPage && !list.isFetchNextPageError && (
              <div className="flex justify-center border-t border-border p-3">
                <Button
                  size="compact"
                  disabled={list.isFetching}
                  loading={list.isFetchingNextPage}
                  loadingLabel="加载中"
                  onClick={() => void list.fetchNextPage()}
                >
                  加载更多会话
                </Button>
              </div>
            )}
          </section>
        </div>
      </div>
    </>
  );
}

export function LivePage() {
  const { sessionId } = useParams();
  const [filters, setFilters] = useState(initial);
  const previous = useRef<string | undefined>(undefined);
  const root = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const row =
      !sessionId && previous.current
        ? document.getElementById("live-row-" + previous.current)
        : null;
    if (row) {
      row.focus({ preventScroll: true });
      row.scrollIntoView({ block: "nearest" });
    } else {
      root.current?.scrollIntoView({ block: "start" });
    }
    previous.current = sessionId;
  }, [sessionId]);
  return (
    <section ref={root} className="scroll-mt-6 space-y-4">
      {sessionId ? (
        <Detail key={sessionId} id={sessionId} />
      ) : (
        <Directory value={filters} update={setFilters} />
      )}
    </section>
  );
}
