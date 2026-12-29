import { useBackgroundPlaybackPage } from "./live/workspacePlayback";
import { useReadingVisit } from "./live/useReadingVisit";
import { useTaskResultOrigin, type TaskResultOrigin } from "./live/useTaskResultOrigin";
import { TaskResultNotice } from "./live/TaskResultNotice";
import { canReprocess } from "./live/stageStatus";
import { LiveReprocess } from "./live/LiveReprocess";
import { summaryBusy, summaryPublished, summaryReadIssue } from "./live/summaryState";
import { readableSummary } from "./live/digestText";
import { LiveProcessing } from "./live/LiveProcessing";
import type { GapPlayer } from "./live/confirmedGap";
import { RecordingDiagnostics } from "./live/RecordingDiagnostics";
import { SearchInput } from "../components/ui/search-input";
import { Pagination } from "../components/Pagination";
import { useLivePagination } from "./live/useLivePagination";
import { useInfiniteQuery, useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useSession } from "../session/SessionProvider";
import { stopRecording } from "../api/recordingStop";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogTitle,
  DialogDescription,
  DialogTrigger,
  DialogClose,
} from "../components/ui/dialog";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { LiveMonitors, type MonitorFilter } from "./LiveMonitors";
import { useLiveMonitors } from "./useLiveMonitors";
import { liveSessionPageRows, useLiveSessions } from "./useLiveSessions";
import {
  allOverviewLive,
  rangeSnapshots,
  readOverviewRange,
  type OverviewRange,
} from "./live/overviewRange";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import {
  getLive,
  getPlayback,
  getTimeline,
  getLiveSummary,
  getTranscript,
  liveDetailInterval,
  livePlaybackInterval,
} from "../api/live";
import { isProblemError } from "../api/client";
import { DeleteRecord } from "../components/DeleteRecord";
import { DetailNotFound } from "../components/DetailNotFound";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { PageHeader } from "../components/PageHeader";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover";
import { History, X, Square, Ellipsis } from "lucide-react";
import { PanelHeader } from "../components/PanelHeader";
import { platform } from "./creatorConfig";
import {
  SessionAvatar,
  SessionStatusBadge,
  SessionInfo,
  SessionColumns,
  SessionRecordRow,
} from "./live/SessionInfo";
import { liveSourceName, liveTitle } from "./live/sessionTitle";
import {
  canReadSummary,
  matchesLiveSession,
  matchesSessionStateFilter,
  type SessionStateFilter,
} from "./live/sessionPresentation";
import { RowSkeletons, DetailSkeleton } from "../components/Loading";
import { RefreshLine } from "../components/ui/skeleton";
import { EmptyState } from "../components/states";
import { Button } from "../components/ui/button";

import { cn } from "../lib/utils";
import { ReadFailure } from "../components/ReadFailure";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { useSyncedBookmarks } from "./live/useSyncedBookmarks";
import { LiveWorkbench } from "./live/LiveWorkbench";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { useTabState } from "../stores/tabState";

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
          title="停止本场录制"
          className="@max-[36rem]:size-8 @max-[36rem]:px-0"
          loading={stop.isPending}
          loadingLabel="封存中"
        >
          <Square aria-hidden className="text-danger" />
          <span className="@max-[36rem]:sr-only">停止本场录制</span>
        </Button>
      </DialogTrigger>
      <DialogContent variant="confirm">
        <DialogHeader>
          <DialogTitle icon={Square}>停止本场录制？</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            保留已录内容，本场不会自动重新录制。直播监控和作品监控设置不变。
          </DialogDescription>
          {stop.isError && (
            <p role="alert" className="text-sm text-danger">
              {stop.error.message}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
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
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Documents({
  progressSeek,
  diagnosticPlayer,
  session,
  origin,
  playbackAllowed,
}: {
  session: Session;
  progressSeek: React.RefObject<((ms: number) => void) | null>;
  origin: TaskResultOrigin | null;
  playbackAllowed: boolean;
  diagnosticPlayer: React.RefObject<GapPlayer | null>;
}) {
  const background = useBackgroundPlaybackPage();
  const { state: incoming, key } = useLocation() as {
    key: string;
    state: {
      noticeSession?: unknown;
      taskSession?: unknown;
      taskStart?: unknown;
      taskSequence?: unknown;
      livePanel?: unknown;
    } | null;
  };
  const state = origin && !origin.task ? null : incoming;
  // 来源任务可能刚完成重跑。只对本次要核对的文档复读，不能把上次打开的缓存当作当前版本。
  const checking = origin && !origin.issue ? incoming?.livePanel : undefined;
  const taskStart =
    state?.taskSession === session.id &&
    typeof state.taskStart === "number" &&
    Number.isSafeInteger(state.taskStart) &&
    state.taskStart >= 0
      ? state.taskStart
      : null;
  const taskSequence =
    state?.taskSession === session.id &&
    typeof state.taskSequence === "number" &&
    Number.isSafeInteger(state.taskSequence) &&
    state.taskSequence >= 0
      ? state.taskSequence
      : null;
  const requestedPanel =
    (state?.noticeSession === session.id || state?.taskSession === session.id) &&
    (state.livePanel === "总结" || state.livePanel === "时间轴")
      ? state.livePanel
      : undefined;
  const openPanel =
    requestedPanel ?? (taskStart !== null || taskSequence !== null ? "逐字稿" : undefined);
  const id = session.content_id;
  const processing = ["PENDING", "RUNNING"].includes(session.ai_state);
  const refreshing = !session.ended_at || processing || session.session_state === "FINALIZING";
  const wasProcessing = useRef(refreshing);
  const client = useQueryClient();
  useEffect(() => {
    if (wasProcessing.current && !refreshing)
      void client.invalidateQueries({ queryKey: ["documents", id] });
    wasProcessing.current = refreshing;
  }, [client, id, refreshing]);
  // 跨场返回可能同时命中详情与索引缓存。先等本次详情成功，再取本次索引。
  // 已核验的播放可跨过短暂轮询失败，但权限撤回后不能再使用旧索引。
  const [verified, setVerified] = useState(false);
  const playback = useQuery({
    enabled: playbackAllowed || verified,
    ...(!verified && { staleTime: 0 }),
    queryKey: ["live", session.id, "playback"],
    queryFn: ({ signal }) => getPlayback(session.id, signal),
    refetchInterval: ({ state }) => livePlaybackInterval(session, !!state.data?.live),
  });
  const transcript = useInfiniteQuery({
    queryKey: ["documents", id, "transcript", "reading"],
    refetchOnMount: checking === "逐字稿" ? "always" : true,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => getTranscript(id, pageParam, signal, "reading"),
    getNextPageParam: (page) => page.next_cursor,
    refetchInterval: refreshing ? 30000 : false,
  });
  const timeline = useQuery({
    queryKey: ["documents", id, "timeline"],
    refetchOnMount: checking === "时间轴" ? "always" : true,
    queryFn: ({ signal }) => getTimeline(id, signal),
    refetchInterval: refreshing ? 30000 : false,
  });
  const ended = canReadSummary(session);
  const summaryActive = summaryBusy(session.analysis_progress);
  const publishedTask = summaryPublished(session.analysis_progress)
    ? session.analysis_progress?.task_id
    : null;
  const summary = useQuery({
    queryKey: ["documents", id, "summary"],
    refetchOnMount: checking === "总结" || requestedPanel === "总结" ? "always" : true,
    queryFn: ({ signal }) => getLiveSummary(id, signal),
    enabled: ended,
    refetchInterval: ({ state }) => {
      if (isProblemError(state.error) && [401, 403, 404].includes(state.error.status)) return false;
      if (summaryActive) return 5000;
      if (
        processing ||
        state.data === null ||
        (publishedTask && publishedTask !== state.data?.task_id)
      )
        return 30000;
      return false;
    },
  });
  const loadedTask = summary.data?.task_id;
  useEffect(() => {
    if (ended && publishedTask && publishedTask !== loadedTask) {
      void client.invalidateQueries({ queryKey: ["documents", id, "summary"] });
    }
  }, [client, ended, id, publishedTask, loadedTask]);
  const reportVersion = summary.data?.version;
  const seenReport = useRef<string | undefined>(undefined);
  const matchesPublication =
    !!publishedTask &&
    session.session_state === "CLOSED" &&
    !summaryReadIssue(session, summary.data, summary.isError);
  useEffect(() => {
    if (!reportVersion || seenReport.current === reportVersion) return;
    const first = !seenReport.current;
    seenReport.current = reportVersion;
    void client.invalidateQueries({ queryKey: ["documents", id, "timeline"] });
    // 首次读到的正式报告与详情发布任务一致时，无需立即重复拉取整场。
    // 版本变化、发布错位及未关场仍需重新核对。
    if (first && matchesPublication) return;
    void client.invalidateQueries({ queryKey: ["live", "detail", session.id] });
  }, [client, id, session.id, reportVersion, matchesPublication]);
  const rows = useMemo(
    () => transcript.data?.pages.flatMap((p) => p.items) ?? [],
    [transcript.data],
  );
  const cursor = transcript.data?.pages.at(-1)?.next_cursor ?? null;
  const repeated = cursor !== null && transcript.data?.pageParams.includes(cursor);
  const playbackDenied =
    isProblemError(playback.error) && [401, 403, 404].includes(playback.error.status);
  const canPlay =
    !playbackDenied &&
    (verified || (playbackAllowed && playback.isFetchedAfterMount && playback.isSuccess));
  const bookmarks = useSyncedBookmarks(
    session.id,
    canPlay && !!(playback.data?.live || playback.data?.items.length),
  );
  if (canPlay !== verified) setVerified(canPlay);
  const transcriptFailed = transcript.isError || !!repeated;
  // 已经读到末页时，新增文字可能刚好滚入下一页。首次打开长场仍按需翻页。
  const caughtUp = useRef<string | null>(null);
  useEffect(() => {
    if (!transcript.data || transcript.isFetching || transcriptFailed) return;
    if (cursor === null) caughtUp.current = id;
    else if (caughtUp.current === id) {
      caughtUp.current = null;
      void transcript.fetchNextPage({ cancelRefetch: false });
    }
  }, [cursor, id, transcript, transcriptFailed]);
  return (
    <LiveWorkbench
      bookmarks={bookmarks}
      progressSeek={progressSeek}
      diagnosticPlayer={diagnosticPlayer}
      taskStart={taskStart}
      taskSequence={taskSequence}
      {...(openPanel ? { openPanel } : {})}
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
        summary: ended && summary.isError && (
          <ReadFailure
            name="整场总结"
            stale={summary.isRefetchError}
            retrying={summary.isFetching}
            retry={() => void summary.refetch()}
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
        playback: playback.isFetchedAfterMount && playback.isError && (
          <ReadFailure
            name="录像索引"
            stale={canPlay && playback.isRefetchError}
            retrying={playback.isFetching}
            retry={() => void playback.refetch()}
          />
        ),
      }}
      nextPageFailed={transcript.isFetchNextPageError || !!repeated}
      key={origin ? key : session.id}
      origin={origin}
      session={session}
      playback={canPlay ? playback.data : undefined}
      segments={rows}
      timeline={timeline.data}
      summary={ended ? (summary.data ?? undefined) : undefined}
      summaryAction={
        !background &&
        playbackAllowed &&
        canReprocess(session) &&
        summary.isSuccess &&
        summary.data &&
        !summary.data.simulated &&
        !summaryReadIssue(session, summary.data, false) ? (
          <LiveReprocess session={session} />
        ) : null
      }
      hasMore={transcript.hasNextPage}
      loading={{
        transcript:
          transcript.isPending ||
          (checking === "逐字稿" && transcript.isFetching && !transcript.isFetchedAfterMount),
        summary:
          ended &&
          (summary.isPending ||
            (checking === "总结" && summary.isFetching && !summary.isFetchedAfterMount)),
        timeline:
          timeline.isPending ||
          (checking === "时间轴" && timeline.isFetching && !timeline.isFetchedAfterMount),
        playback: playbackAllowed && !playback.isFetchedAfterMount,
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

function LiveRecord({ id }: { id: string }) {
  const diagnosticPlayer = useRef<GapPlayer | null>(null);
  const { state } = useLocation() as {
    state: { noticeSession?: unknown; noticePanel?: unknown } | null;
  };
  const panel = state?.noticeSession === id ? state.noticePanel : null;
  const [manual, setManual] = useState<string | null>(null);
  const progressSeek = useRef<((ms: number) => void) | null>(null);
  const background = useBackgroundPlaybackPage();
  const inspecting = useRef(panel === "processing");
  useEffect(() => {
    if (background) inspecting.current = false;
  }, [background]);
  const detail = useQuery({
    refetchOnMount: "always",
    queryKey: ["live", "detail", id],
    queryFn: ({ signal }) => getLive(id, signal, inspecting.current),
    refetchInterval: ({ state }) =>
      isProblemError(state.error) && [401, 403, 404].includes(state.error.status)
        ? false
        : liveDetailInterval(state.data),
  });
  const refreshDetail = detail.refetch;
  // 仅复用本次进入后仍新鲜的完整终态快照。继续遵守查询失效和实时轮询。
  const canReuseProgress =
    detail.isFetchedAfterMount &&
    detail.isSuccess &&
    !detail.isFetching &&
    !detail.isStale &&
    detail.data.session_state === "CLOSED" &&
    detail.data.ai_state === "SUCCESS" &&
    liveDetailInterval(detail.data) === false &&
    !!detail.data.processing &&
    !!detail.data.stage_health?.every((stage) => stage.counts);
  // 与 Documents 共用查询函数，断线重建快照时任一订阅者都能安全重读。
  const playbackEvidence = useQuery({
    queryKey: ["live", id, "playback"],
    enabled: false,
    queryFn: ({ signal }) => getPlayback(id, signal),
  });
  const session =
    isProblemError(detail.error) && [401, 403, 404].includes(detail.error.status)
      ? undefined
      : detail.data;
  const topicIndex = useQuery({
    queryKey: ["documents", session?.content_id, "timeline"],
    enabled: false,
    queryFn: ({ signal }) => {
      if (!session) throw new Error("缺少场次");
      return getTimeline(session.content_id, signal);
    },
  });
  // 与阅读区共用一次请求。进度接口可能先于正文刷新，不把上一轮报告当成本轮交付。
  const report = useQuery<ApiSchemas["LiveTranscriptSummary"] | null>({
    queryKey: ["documents", session?.content_id, "summary"],
    enabled: false,
    queryFn: ({ signal }) => {
      if (!session) throw new Error("缺少场次");
      return getLiveSummary(session.content_id, signal);
    },
  });
  // 打开前的基础详情只用于页面。确认本次请求返回后，才允许降级显示旧接口的简版。
  const [inspectionStarted, setInspectionStarted] = useState(panel === "processing");
  const refreshReport = report.refetch;
  const retryReport =
    !!session &&
    canReadSummary(session) &&
    summaryPublished(session.analysis_progress) &&
    report.isError &&
    !(isProblemError(report.error) && [401, 403, 404].includes(report.error.status));
  const inspectProgress = useCallback(
    (open: boolean) => {
      if (inspecting.current === open) return;
      inspecting.current = open;
      setInspectionStarted(open);
      if (open && !canReuseProgress) void refreshDetail();
      if (open && retryReport) void refreshReport({ cancelRefetch: false });
    },
    [refreshDetail, canReuseProgress, refreshReport, retryReport],
  );
  useReadingVisit(session, detail.error);
  const origin = useTaskResultOrigin(state, session, id);
  if (isProblemError(detail.error) && detail.error.status === 404)
    return <DetailNotFound backTo="/live" />;
  const noRecording =
    session &&
    (session.recording_state === "NOT_RECORDED" ||
      (session.recording_state === "PERMISSION_REVIEW" && session.recorded_ms === 0));
  const name = session ? liveSourceName(session) : undefined;
  return (
    <>
      {session && <ManualCopy text={manual} close={() => setManual(null)} />}
      <DetailPageHeader
        title={session ? liveTitle(session) : "直播详情"}
        showAvatarOnMobile
        avatar={session && <SessionAvatar session={session} name={name} large />}
        status={
          session && (
            <>
              <SessionStatusBadge session={session} />
              <span className="inline-flex shrink-0 items-center gap-0.5 text-xs font-normal tabular-nums text-muted">
                <span title={session.id}>#{session.id.slice(0, 8)}</span>
                <CopyValue
                  label="场次编号"
                  value={session.id}
                  compact
                  className="size-6 rounded-md [&_svg]:size-3.5"
                  onBlocked={setManual}
                />
              </span>
            </>
          )
        }
        actions={
          session &&
          !background && (
            <>
              <RecordingDiagnostics
                key={"diag-" + session.id}
                defaultOpen={panel === "recording"}
                session={session}
                gapPending={!!playbackEvidence.data?.media_gap_pending}
                playback={{
                  index:
                    playbackEvidence.isError || noRecording ? undefined : playbackEvidence.data,
                  failed: playbackEvidence.isError,
                  stale: !detail.isFetchedAfterMount || !detail.isSuccess,
                  seek: (request) => diagnosticPlayer.current?.(request) ?? false,
                }}
              />
              <LiveProcessing
                key={"process-" + session.id}
                session={session}
                defaultOpen={panel === "processing"}
                onInspect={inspectProgress}
                inspection={{
                  synced: detail.dataUpdatedAt,
                  loading: !inspectionStarted || detail.isFetching,
                  retryReport:
                    retryReport && !report.isFetching ? () => void refreshReport() : undefined,
                  failed: detail.isRefetchError,
                  retry: () => void refreshDetail(),
                  playback:
                    detail.isSuccess &&
                    playbackEvidence.isSuccess &&
                    playbackEvidence.isFetchedAfterMount &&
                    !playbackEvidence.data.media_gap_pending &&
                    playbackEvidence.data.session_id === id
                      ? playbackEvidence.data
                      : undefined,
                  timeline:
                    topicIndex.isSuccess && topicIndex.data?.content_id === session.content_id
                      ? topicIndex.data
                      : undefined,
                  seek: progressSeek,
                  previousReadable:
                    !!report.data &&
                    !report.isError &&
                    report.data.session_id === id &&
                    report.data.content_id === session.content_id &&
                    !report.data.simulated &&
                    !!readableSummary(report.data),
                }}
                allowReprocess={
                  detail.isFetchedAfterMount && detail.isSuccess && canReprocess(session)
                }
                reportIssue={
                  session.processing || canReadSummary(session)
                    ? summaryReadIssue(session, report.data, report.isError)
                    : undefined
                }
              />
              <Popover key={session.id}>
                <PopoverTrigger asChild>
                  <Button title="更多操作" className="@max-[36rem]:size-8 @max-[36rem]:px-0">
                    <Ellipsis aria-hidden />
                    <span className="@max-[36rem]:sr-only">更多操作</span>
                  </Button>
                </PopoverTrigger>
                <PopoverContent
                  align="end"
                  aria-label="本场操作"
                  className="flex flex-col gap-1 p-2"
                >
                  <StopRecording session={session} />
                  <DeleteRecord
                    kind="live"
                    id={session.id}
                    name={liveTitle(session) + " · " + (name ?? "直播场次")}
                    revision={session.revision}
                    disabled={detail.isError}
                    blocker={
                      session.session_state !== "CLOSED" && session.session_state !== "INTERRUPTED"
                        ? "本场直播尚未结束，请在直播结束后再删除。"
                        : session.delete_blocker
                    }
                    failedAsrAbandonCount={session.failed_asr_abandon_count ?? 0}
                  />
                </PopoverContent>
              </Popover>
            </>
          )
        }
      >
        {session && <SessionInfo session={session} name={name} detail />}
      </DetailPageHeader>
      {detail.isPending && <DetailSkeleton layout="live" label="正在读取直播详情" />}
      {detail.isError && (
        <section aria-label="直播会话">
          <ReadFailure
            name="直播会话"
            message={
              isProblemError(detail.error) && detail.error.forbidden
                ? "无权查看该直播会话。"
                : undefined
            }
            stale={!!session && detail.isRefetchError}
            retrying={detail.isFetching}
            retry={() => void detail.refetch()}
          />
        </section>
      )}
      {session && (
        <>
          {noRecording && origin && (
            <TaskResultNotice origin={origin} message="本场无可读资料，无法核对任务结果版本。" />
          )}
          {session.recording_state === "PERMISSION_REVIEW" && session.recorded_ms === 0 ? (
            <EmptyState
              title="媒体服务器拒绝访问"
              description="本场未录制。请核查直播间的公开播放与录制权限。系统不会自动重试。"
            />
          ) : session.recording_state === "NOT_RECORDED" ? (
            <EmptyState
              title="本场未录制"
              description="仅记录了直播状态，暂无录像、逐字稿或时间轴。"
            />
          ) : (
            <Documents
              progressSeek={progressSeek}
              diagnosticPlayer={diagnosticPlayer}
              session={session}
              origin={origin}
              playbackAllowed={detail.isFetchedAfterMount && detail.isSuccess}
            />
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
  ["INTERRUPTED", "已停止跟踪"],
  ["CLOSED", "已结束"],
  ["recorded", "已录制"],
  ["recording_error", "录制异常"],
] as const satisfies readonly (readonly [SessionStateFilter, string])[];
type Filters = {
  monitor: MonitorFilter;
  scope: Scope | null;
  collapsed: boolean;
  state: SessionStateFilter;
  search: string;
};
const initial: Filters = {
  scope: null,
  collapsed: false,
  monitor: "all",
  state: "all",
  search: "",
};

type LiveSnapshot = { source: string; value: Filters };

function validSnapshot(filters: Partial<Filters> | undefined, range: OverviewRange) {
  if (!filters || typeof filters.search !== "string" || typeof filters.collapsed !== "boolean")
    return false;
  if (
    !sessionFilters.some(([state]) => state === filters.state) ||
    typeof filters.monitor !== "string" ||
    !["all", "LIVE", "OFFLINE", "UNKNOWN"].includes(filters.monitor)
  )
    return false;
  const { scope } = filters;
  // 限定范围隐藏监控栏，失效的博主筛选不能覆盖总览指定的平台。
  return (
    scope === null ||
    (!range.limited &&
      typeof scope?.creator_id === "string" &&
      !!scope.creator_id.trim() &&
      typeof scope.name === "string" &&
      ["douyin", "bilibili"].includes(scope.platform))
  );
}

let lastVisitedSessionId: string | undefined;

function Directory({
  value,
  update,
  range,
}: {
  value: Filters;
  update: (value: Filters) => void;
  range?: OverviewRange;
}) {
  const [params, setParams] = useSearchParams();
  const monitor = params.get("monitor");
  const collapsed = !!range?.limited || (!monitor && value.collapsed);
  const monitors = useLiveMonitors(!range?.limited);
  const serverQuery = useDebouncedValue(value.search.trim(), 220);
  const list = useLiveSessions({
    ...range?.query,
    ...(serverQuery ? { q: serverQuery } : {}),
    ...(value.scope ? { creator_id: value.scope.creator_id, platform: value.scope.platform } : {}),
    ...(value.state !== "all" ? { state: value.state } : {}),
  });
  const pagination = useLivePagination(
    range ? "live.overview.page" : "live.page",
    JSON.stringify([value.search, value.scope, value.state, ...(range ? [range.href] : [])]),
    list,
    { source: range?.href, ready: value.search.trim() === serverQuery },
  );
  const pageRows = liveSessionPageRows(list.data?.pages ?? [], pagination.page).filter(
    (row) => !range || range.matches(row),
  );
  const preview = list.isPlaceholderData || value.search.trim() !== serverQuery;
  const visibleFilter = monitor ? "all" : value.monitor;
  // 输入防抖与旧接口期间保留即时预览。正式查询完成后完全采用服务端筛选和计数。
  const rows =
    preview || pagination.controls.total == null
      ? pageRows.filter(
          (s) =>
            (!value.scope || sameSource(value.scope, s)) &&
            matchesSessionStateFilter(s, value.state) &&
            matchesLiveSession(s, value.search),
        )
      : pageRows;
  const records = useRef<HTMLElement>(null);
  const revealRecords = () => {
    records.current?.focus({ preventScroll: true });
    records.current?.scrollIntoView({ block: "start" });
  };
  const reset = () => {
    update({ ...value, scope: null, state: "all", search: "" });
    revealRecords();
  };
  const choose = ({ creator_id, platform }: Scope, name: string) => {
    const scope = { creator_id, platform, name };
    update({ ...value, scope: sameSource(value.scope, scope) ? null : scope });
    revealRecords();
  };
  const query = value.search.trim();
  const filtered = !!query || value.state !== "all" || !!value.scope;
  const count = preview ? null : pagination.controls.total;

  return (
    <>
      <PageHeader
        description={
          range?.limited
            ? "按总览的发现时间查找，包含符合条件的在播场次。"
            : "点「查看直播记录」按博主和平台筛选，点记录打开场次。"
        }
      />
      {range && (
        <div
          role="region"
          aria-label="来自总览的直播范围"
          className="surface-panel flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2 text-sm"
        >
          <Link
            className="inline-flex items-center text-accent hover:underline pointer-coarse:min-h-11"
            to="/"
          >
            返回总览
          </Link>
          <span className="min-w-0 break-words">
            {range.platform ? platform[range.platform] : "全部平台"}
            {(range.start || range.end) &&
              ` · 发现日期（北京时间）${range.start || "不限"} 至 ${range.end || "不限"}`}
          </span>
          {range.limited && (
            <Link
              className="inline-flex items-center text-accent hover:underline pointer-coarse:min-h-11"
              to={allOverviewLive}
            >
              全部直播
            </Link>
          )}
          <Link
            to="/live"
            className="inline-flex items-center text-secondary hover:underline pointer-coarse:min-h-11"
          >
            返回原直播列表
          </Link>
        </div>
      )}
      <div className="@container">
        <div
          className={cn(
            "grid grid-cols-1 items-start gap-4",
            !collapsed && "@[61rem]:grid-cols-[minmax(19rem,27%)_minmax(0,1fr)]",
          )}
        >
          {!range?.limited && (
            <LiveMonitors
              query={monitors}
              filter={visibleFilter}
              source={monitor}
              records={{
                selected: (m) => sameSource(value.scope, m),
                choose,
              }}
              collapsed={collapsed}
              toggle={() => {
                if (monitor) setParams({}, { replace: true });
                update({ ...value, collapsed: !collapsed });
              }}
              setFilter={(next) => {
                if (monitor) setParams({}, { replace: true });
                update({ ...value, collapsed: false, monitor: next });
              }}
            />
          )}
          <section
            ref={records}
            tabIndex={-1}
            aria-label={range?.limited ? "总览直播记录" : "全部直播记录"}
            className="@container surface-panel relative min-w-0 scroll-mt-4"
          >
            <RefreshLine active={list.isRefetching} />
            <PanelHeader
              icon={History}
              title={range?.limited ? "总览直播记录" : "全部直播记录"}
              filterLabel="筛选直播记录"
              options={sessionFilters}
              value={value.state}
              onChange={(state) => update({ ...value, state })}
              summary={
                <div className="flex flex-wrap items-center gap-2">
                  {list.data && (
                    <span role="status" className="text-xs tabular-nums text-secondary">
                      {preview
                        ? "正在查询全部记录…"
                        : count == null
                          ? `本页 ${rows.length} 场`
                          : `共 ${count} 场`}
                    </span>
                  )}
                  {filtered && rows.length > 0 && (
                    <Button
                      size="compact"
                      variant="ghost"
                      className="px-1.5 text-accent"
                      onClick={reset}
                    >
                      清除筛选
                    </Button>
                  )}
                </div>
              }
              tools={
                <div className="relative w-full @[32rem]:w-72">
                  <SearchInput
                    label="搜索直播记录"
                    placeholder="搜索标题、昵称、ID、平台、时间或状态"
                    title="搜索全部直播记录的标题、平台昵称、博主名、场次 ID、平台、时间、状态、时长或 AI 提示"
                    value={value.search}
                    onChange={(search) => update({ ...value, search })}
                    clearLabel="清空直播搜索"
                  />
                </div>
              }
            />
            {value.scope && (
              <div className="mx-4 mt-3 flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-md bg-accent-soft px-2.5 py-1 text-xs font-medium text-accent hover:bg-accent/15"
                  aria-label="移除博主和平台筛选"
                  onClick={() => {
                    update({ ...value, scope: null });
                    records.current?.focus({ preventScroll: true });
                  }}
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
              <EmptyState
                title={
                  pageRows.length
                    ? "本页记录中没有匹配结果"
                    : filtered
                      ? "没有匹配的直播记录"
                      : "暂无直播会话"
                }
                description={
                  preview
                    ? "正在查找其他场次，请稍候。"
                    : filtered
                      ? "请尝试其他关键词或筛选条件。"
                      : "为博主开启直播监控后，新发现的场次会显示在这里。"
                }
                action={
                  filtered ? (
                    <Button size="compact" onClick={reset}>
                      清除筛选
                    </Button>
                  ) : undefined
                }
              />
            )}
            {rows.length > 0 && (
              <div className="mt-3 divide-y divide-border border-t border-border">
                <SessionColumns />
                {rows.map((s) => (
                  <SessionRecordRow key={s.id} session={s} />
                ))}
              </div>
            )}
            {!preview && pagination.hint && (
              <p role="status" className="px-4 py-2 text-xs text-secondary">
                {pagination.hint}
              </p>
            )}
            {!preview && <Pagination sticky {...pagination.controls} />}
          </section>
        </div>
      </div>
    </>
  );
}

export function LivePage() {
  const { sessionId } = useParams();
  const [params] = useSearchParams();
  const monitor = params.get("monitor");
  const [filters, setFilters] = useTabState<Filters>("live.filters", initial);
  const range = readOverviewRange(params);
  const [recent, saveRecent] = useTabState<LiveSnapshot | LiveSnapshot[] | null>(
    "live.overview.filters",
    null,
  );
  const [, setParams] = useSearchParams();
  const snapshots = rangeSnapshots(recent, range?.href);
  const fromOverview = params.has("refined") ? snapshots.current?.value : initial;
  const previous = useRef<string | undefined>(undefined);
  const root = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (sessionId) {
      previous.current = sessionId;
      lastVisitedSessionId = sessionId;
      return;
    }
    if (monitor) {
      previous.current = lastVisitedSessionId = undefined;
      return;
    }
    const returningTo = previous.current ?? lastVisitedSessionId;
    if (!returningTo) {
      root.current?.scrollIntoView({ block: "start" });
      return;
    }
    let attempts = 0;
    let timer = 0;
    const controller = new AbortController();
    const { signal } = controller;
    const stop = () => {
      controller.abort();
      window.clearTimeout(timer);
      observer.disconnect();
    };
    const finish = () => {
      previous.current = undefined;
      if (lastVisitedSessionId === returningTo) lastVisitedSessionId = undefined;
      stop();
    };
    const reveal = () => {
      if (signal.aborted || timer !== 0) return;
      const row = document.getElementById("live-row-" + returningTo);
      if (row) {
        finish();
        row.focus({ preventScroll: true });
        row.scrollIntoView({ block: "nearest" });
        return;
      }
      if (attempts++ < 40)
        timer = window.setTimeout(() => {
          timer = 0;
          reveal();
        }, 20);
      else {
        finish();
        root.current?.scrollIntoView({ block: "start" });
      }
    };
    const observer = new MutationObserver(reveal);
    // 返回定位只在用户尚未继续操作时有效，慢列表不能抢走搜索或筛选焦点。
    for (const event of ["pointerdown", "keydown", "focusin", "wheel"]) {
      document.addEventListener(event, finish, { capture: true, passive: true, signal });
    }
    observer.observe(root.current ?? document.body, { childList: true, subtree: true });
    reveal();
    return stop;
  }, [sessionId, monitor]);
  return (
    <section
      ref={root}
      data-live-detail={sessionId ? "" : undefined}
      className={cn(
        "scroll-mt-6 space-y-4",
        sessionId &&
          "@[51rem]/workspace:flex @[51rem]/workspace:h-full @[51rem]/workspace:min-h-0 @[51rem]/workspace:flex-col @[51rem]/workspace:gap-4 @[51rem]/workspace:space-y-0 [&>header]:shrink-0",
      )}
    >
      {sessionId ? (
        <LiveRecord key={sessionId} id={sessionId} />
      ) : range === null ? (
        <EmptyState
          title="总览的直播范围无效"
          description="请返回总览重新选择平台和日期。"
          action={
            <Link to="/" className="text-accent">
              返回总览
            </Link>
          }
        />
      ) : range && (!fromOverview || !validSnapshot(fromOverview, range)) ? (
        <EmptyState
          title="此前的直播筛选已失效"
          description="本机没有对应的筛选记录，请选择要重新查看的范围。"
          action={
            <div className="flex flex-wrap justify-center gap-4">
              <Link to="/" className="text-accent">
                返回总览
              </Link>
              <Link to={range.href} replace className="text-accent">
                {range.limited ? "仅按总览范围查看" : "查看全部直播"}
              </Link>
            </div>
          }
        />
      ) : range && fromOverview ? (
        <Directory
          key={range.href}
          range={range}
          value={fromOverview}
          update={(next) => {
            saveRecent(snapshots.save({ source: range.href, value: next }));
            if (!params.has("refined"))
              setParams({ ...Object.fromEntries(params), refined: "1" }, { replace: true });
          }}
        />
      ) : (
        <Directory value={filters} update={setFilters} />
      )}
    </section>
  );
}
