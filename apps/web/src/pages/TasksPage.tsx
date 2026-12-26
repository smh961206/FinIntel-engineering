import { SearchInput } from "../components/ui/search-input";
import { SegmentedControl } from "../components/ui/segmented-control";
import { PanelTitle } from "../components/PanelHeader";
import { measureToolbar } from "../lib/stickyOffset";
import { Pagination } from "../components/Pagination";
import { cursorPageItems, useCursorPagination } from "../lib/usePagination";
import { DetailNotFound } from "../components/DetailNotFound";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { DetailPageHeader } from "../components/DetailPageHeader";
import {
  ArrowLeft,
  ArrowUpRight,
  Layers,
  List,
  ListChecks,
  Plus,
  RadioTower,
  SquarePlay,
  X,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { PageHeader } from "../components/PageHeader";
import { isProblemError } from "../api/client";
import { getLive } from "../api/live";
import { queryKeys } from "../api/queryKeys";
import { getHealth, runtimeMode } from "../api/session";
import { getTask, listTasks, type Task } from "../api/tasks";
import { PlatformLogo } from "../components/PlatformLogo";
import { ReadFailure } from "../components/ReadFailure";
import { RowSkeletons, DetailSkeleton } from "../components/Loading";
import { RefreshLine, Skeleton } from "../components/ui/skeleton";
import { EmptyState, ErrorState, ForbiddenState, RefreshWarning } from "../components/states";
import { taskStateLabels, TaskStatusBadge } from "../components/taskStatus";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Select } from "../components/ui/select";
import { useSession } from "../session/SessionProvider";
import { TaskColumns, TaskIcon, TaskRows } from "./TaskRow";
import { TaskIdentifier, TaskMoreDetailsButton, TaskPanels } from "./TaskDetails";
import { visibleSession } from "./taskGuidance";
import { useReviewReturn } from "./promptReviewNavigation";
import {
  terminalTaskStates,
  liveResultTarget,
  isPromptReviewKind,
  isTaskKindGroup,
  isTaskStateFilter,
  promptReviewSourceLabel,
  taskKindTitle,
  taskKindGroups,
  taskKinds,
  taskKindsForFilter,
  taskSections,
  taskStateFilterGroup,
  taskStateFilters,
  taskStatesForFilter,
} from "./taskPresentation";
import { useLayoutStore } from "../stores/layoutStore";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { useTabState } from "../stores/tabState";
import { TaskCreateSheet } from "./TaskCreateSheet";
import { platform } from "./creatorConfig";
import { SessionStatusBadge } from "./live/SessionInfo";
import { sessionTimes } from "./live/sessionPresentation";
import { liveTitle } from "./live/sessionTitle";
import { readSequenceFilter, readSessionFilter, sliceLabel } from "./live/sessionTasks";

const taskStates = Object.keys(taskStateLabels) as Task["state"][];

function readStateFilter(requested: string | null, persisted: string) {
  const allowed = (value: string) =>
    taskStates.includes(value as Task["state"]) || isTaskStateFilter(value);
  if (requested && allowed(requested)) return requested;
  if (allowed(persisted)) return persisted;
  return "";
}

function readKindFilter(value: string) {
  if (!value || isTaskKindGroup(value) || value in taskKinds) return value;
  return "";
}

function problemText(error: unknown): string {
  return isProblemError(error)
    ? `${error.problem.title}（${error.problem.code}）${error.problem.detail ?? ""}`
    : "请求失败，请检查本地 API 与网络连接。";
}

function LiveOriginInfo({ sessionId }: { sessionId: string }) {
  const query = useQuery({
    queryKey: ["live", "detail", sessionId],
    queryFn: ({ signal }) => getLive(sessionId, signal),
    refetchInterval: 15000,
  });
  if (query.isPending)
    return (
      <div role="status" aria-label="正在读取本场直播信息" className="grid min-w-0 gap-1.5 py-0.5">
        <Skeleton className="h-4 w-44 max-w-full" />
        <Skeleton className="h-3 w-64 max-w-full" />
      </div>
    );
  if (!query.data)
    return (
      <div className="min-w-0 py-0.5">
        <ReadFailure
          name="本场直播信息"
          retrying={query.isFetching}
          retry={() => void query.refetch()}
        />
      </div>
    );
  const session = query.data;
  const times = sessionTimes(session);
  const creator = session.creator_name?.trim() || session.platform_nickname?.trim() || "博主未获取";
  return (
    <div className="grid min-w-0 gap-1">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <span
          className="min-w-0 break-words text-sm font-semibold leading-5 text-ink"
          title={liveTitle(session)}
        >
          {liveTitle(session)}
        </span>
        <span className="shrink-0 font-mono text-xs tabular-nums text-muted" title={session.id}>
          #{session.id.slice(0, 8)}
        </span>
        <SessionStatusBadge session={session} inLink />
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs leading-5 text-secondary">
        <span className="inline-flex min-w-0 items-center gap-1.5">
          <PlatformLogo platform={session.platform} compact />
          <span>{platform[session.platform]}</span>
          <span aria-hidden className="text-muted">
            ·
          </span>
          <span className="min-w-0 break-words" title={creator}>
            {creator}
          </span>
        </span>
        <span aria-hidden className="text-muted">
          ·
        </span>
        <time
          dateTime={times.time}
          title={`${times.startKind} ${times.start}`}
          className="whitespace-nowrap tabular-nums"
        >
          {times.startKind} {times.start}
        </time>
      </div>
      {query.isError && (
        <ReadFailure
          name="本场直播信息"
          stale
          retrying={query.isFetching}
          retry={() => void query.refetch()}
        />
      )}
    </div>
  );
}

export function TasksPage() {
  const { taskId } = useParams();
  return taskId === undefined ? <TaskListPage /> : <TaskDetailPage key={taskId} taskId={taskId} />;
}

function TaskListPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { csrfToken } = useSession();
  const [searchParams, setSearchParams] = useSearchParams();
  const [createOpen, setCreateOpen] = useState(false);
  const persistedState = useLayoutStore((store) => store.taskStateFilter);
  const setPersistedState = useLayoutStore((store) => store.setTaskStateFilter);
  const requestedState = searchParams.get("state");
  const state = readStateFilter(requestedState, persistedState);
  const exactState = taskStates.includes(state as Task["state"]);
  const stateGroup = taskStateFilterGroup(state);
  const liveSessionId = readSessionFilter(searchParams.get("live_session_id"));
  const unrecovered = stateGroup === "failed" && searchParams.get("unrecovered") === "1";
  const sequence = liveSessionId ? readSequenceFilter(searchParams.get("sequence")) : null;
  const invalidScope =
    (searchParams.has("live_session_id") &&
      (!liveSessionId || searchParams.getAll("live_session_id").length !== 1)) ||
    (searchParams.has("sequence") &&
      (sequence === null || searchParams.getAll("sequence").length !== 1));
  const patchParams = (update: (next: URLSearchParams) => void) => {
    const next = new URLSearchParams(searchParams);
    update(next);
    setSearchParams(next, { replace: true });
  };
  const setStateFilter = (nextState: string) => {
    setPersistedState(nextState);
    patchParams((next) => {
      if (nextState === "") next.delete("state");
      else next.set("state", nextState);
      if (nextState !== "failed" && nextState !== "FAILED") next.delete("unrecovered");
    });
  };
  const healthQuery = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
  });
  const [grouped, setGrouped] = useTabState("tasks.grouped", true);
  const [storedKind, setStoredKind] = useTabState("tasks.kind", "");
  const requestedKind = searchParams.get("kind");
  const kind = readKindFilter(requestedKind ?? storedKind);
  const setKind = (nextKind: string) => {
    setStoredKind(nextKind);
    patchParams((next) => {
      if (nextKind) next.set("kind", nextKind);
      else next.delete("kind");
    });
  };
  const [search, setSearch] = useTabState("tasks.search", "");
  const query = search.trim().toLowerCase();
  const debouncedQuery = useDebouncedValue(search.trim(), 220);
  const serverQuery = query ? debouncedQuery : "";
  const tasksQuery = useInfiniteQuery({
    enabled: !invalidScope,
    queryKey: [
      ...queryKeys.tasks,
      "list",
      state,
      kind,
      serverQuery,
      liveSessionId,
      unrecovered,
      sequence,
    ],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const states = exactState ? [] : taskStatesForFilter(state);
      const kinds = taskKindsForFilter(kind);
      return listTasks({
        limit: 25,
        signal,
        ...(pageParam === null ? {} : { cursor: pageParam }),
        ...(isTaskKindGroup(kind) ? { kinds: kinds.join(",") } : kind ? { kind } : {}),
        ...(exactState
          ? { state: state as Task["state"] }
          : states.length
            ? { states: states.join(",") }
            : {}),
        ...(serverQuery ? { q: serverQuery } : {}),
        ...(liveSessionId ? { live_session_id: liveSessionId } : {}),
        ...(unrecovered ? { unrecovered: true } : {}),
        ...(sequence !== null ? { sequence } : {}),
      });
    },
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
  const fakeMode = healthQuery.data !== undefined && runtimeMode(healthQuery.data) === "fake";
  const pagination = useCursorPagination(
    "tasks.page",
    JSON.stringify([state, kind, search, liveSessionId, unrecovered, sequence]),
    tasksQuery,
  );
  const matches = cursorPageItems(tasksQuery.data?.pages ?? [], pagination.page);
  const [collapsed, setCollapsed] = useTabState<string[]>("tasks.collapsed", []);
  const sections = taskSections(matches, grouped);
  const groupIds = sections.flatMap(({ id }) => (id === null ? [] : [id]));
  const collapsePage = groupIds.some((id) => !collapsed.includes(id));
  const toggle = (ids: string[], collapse: boolean) => {
    setCollapsed((previous) => {
      const rest = previous.filter((id) => !ids.includes(id));
      return collapse ? [...rest, ...ids].slice(-100) : rest;
    });
  };
  const forbidden = isProblemError(tasksQuery.error) && tasksQuery.error.forbidden;
  const clearFilters = (scope: "ordinary" | "whole-session" | "remove-session") => {
    setStoredKind("");
    if (scope !== "remove-session") setSearch("");
    setPersistedState("");
    patchParams((next) => {
      if (scope === "remove-session") next.delete("live_session_id");
      if (scope !== "ordinary") next.delete("sequence");
      for (const key of ["unrecovered", "kind", "state"]) next.delete(key);
    });
  };
  const ordinaryFilters = Boolean(state || kind || query || unrecovered);
  const extraFilters = ordinaryFilters || sequence !== null;
  const filtered = Boolean(liveSessionId || extraFilters);

  if (invalidScope)
    return (
      <section className="surface-panel" data-testid="tasks-page" aria-label="任务列表">
        <EmptyState
          title="直播或分片来源无效，无法定位任务"
          action={
            <Button size="compact" onClick={() => clearFilters("remove-session")}>
              移除无效范围
            </Button>
          }
        />
      </section>
    );

  return (
    <div className="@container space-y-5" data-testid="tasks-page">
      <PageHeader
        description="查看执行进度，关闭页面不影响后台任务"
        badge={
          fakeMode ? <Badge className="border-warning/35 text-warning">Fake 环境</Badge> : null
        }
      >
        {fakeMode ? (
          <Button variant="secondary" onClick={() => setCreateOpen(true)}>
            <Plus aria-hidden="true" />
            新建模拟任务
          </Button>
        ) : null}
      </PageHeader>

      {fakeMode && (
        <TaskCreateSheet
          open={createOpen}
          onOpenChange={setCreateOpen}
          csrfToken={csrfToken}
          onCreated={(taskId) => {
            setCreateOpen(false);
            void queryClient.invalidateQueries({ queryKey: queryKeys.tasks });
            void queryClient.invalidateQueries({ queryKey: queryKeys.snapshot });
            void navigate(`/tasks/${taskId}`);
          }}
        />
      )}

      <section className="surface-panel relative overflow-clip" aria-label="任务列表">
        <RefreshLine active={tasksQuery.isRefetching} />
        <PanelTitle
          icon={ListChecks}
          title="任务列表"
          summary={
            <div className="flex flex-wrap items-center gap-1 empty:hidden">
              {!forbidden && groupIds.length > 0 && (
                <Button
                  size="compact"
                  variant="ghost"
                  className="px-1.5"
                  onClick={() => toggle(groupIds, collapsePage)}
                >
                  {collapsePage ? "收起本页" : "展开本页"}
                </Button>
              )}
              {matches.length > 0 && ordinaryFilters && (
                <Button
                  size="compact"
                  variant="ghost"
                  className="px-1.5 text-accent"
                  onClick={() => clearFilters("ordinary")}
                >
                  清除筛选
                </Button>
              )}
            </div>
          }
        />
        <div ref={measureToolbar} className="list-toolbar">
          <span className="sr-only" aria-live="polite" aria-busy={tasksQuery.isPending}>
            本页 {matches.length} 项
          </span>
          {liveSessionId && (
            <div
              role="region"
              aria-label="来自直播的本场筛选"
              className="mb-3 flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2 rounded-lg border border-accent/20 bg-accent-soft px-3 py-2.5 text-xs"
            >
              <div className="flex min-w-0 flex-1 basis-64 items-start gap-2.5">
                <span className="inline-flex h-5 shrink-0 items-center gap-1.5 font-medium text-accent">
                  <RadioTower aria-hidden className="size-3.5" />
                  来自直播
                </span>
                <span aria-hidden className="mt-0.5 h-3.5 w-px shrink-0 bg-accent/20" />
                <div className="min-w-0 flex-1">
                  <LiveOriginInfo sessionId={liveSessionId} />
                </div>
              </div>
              <span className="ml-auto flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1">
                {unrecovered && (
                  <span className="rounded-full border border-danger/25 bg-danger/10 px-2 py-0.5 font-medium text-danger">
                    未恢复失败
                  </span>
                )}
                {sequence !== null && (
                  <Button
                    size="compact"
                    className="h-7 gap-1 rounded-full border-accent/20 px-2 text-accent"
                    aria-label={`清除「${sliceLabel(sequence)}」筛选`}
                    onClick={() => patchParams((next) => next.delete("sequence"))}
                  >
                    {sliceLabel(sequence)} <X aria-hidden />
                  </Button>
                )}
                <Link
                  className="inline-flex h-7 items-center gap-1 rounded-md px-2 font-medium text-accent transition-colors hover:bg-surface focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
                  to={"/live/" + liveSessionId}
                >
                  <ArrowLeft aria-hidden className="size-3.5" />
                  返回直播
                </Link>
                <Button
                  size="compact"
                  variant="ghost"
                  className="h-7 gap-1 px-2 text-secondary"
                  onClick={() => clearFilters("remove-session")}
                >
                  <X aria-hidden className="size-3.5" />
                  清除本场
                </Button>
              </span>
            </div>
          )}
          <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 @[820px]:flex @[820px]:gap-3">
            <SegmentedControl
              label="任务视图"
              className="col-start-2 row-start-2 @max-[420px]:[&_svg]:hidden"
              options={[
                [true, "分组", Layers],
                [false, "平铺", List],
              ]}
              value={grouped}
              onChange={setGrouped}
            />
            <div className="col-span-full flex min-w-0 flex-wrap items-center gap-2 @[820px]:ml-auto @[820px]:gap-3">
              <SegmentedControl
                label="状态筛选"
                className="@max-[380px]:grid @max-[380px]:w-full @max-[380px]:grid-cols-3"
                value={stateGroup}
                onChange={setStateFilter}
                options={taskStateFilters.map((item) => [item.id, item.label] as const)}
              />
              {exactState && stateGroup === "active" && (
                <span className="text-xs text-secondary">
                  {taskStateLabels[state as Task["state"]]}
                </span>
              )}
              <Select
                aria-label="任务类型筛选"
                className="w-full min-w-0 truncate @[820px]:w-44"
                value={kind}
                onChange={(event) => setKind(event.target.value)}
              >
                <option value="">全部类型</option>
                {taskKindGroups.map((group) => (
                  <optgroup key={group.id} label={group.label}>
                    <option value={group.id}>全部{group.label}</option>
                    {group.kinds.map((value) => (
                      <option key={value} value={value}>
                        {taskKinds[value]}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </Select>
            </div>
            <div className="relative col-start-1 row-start-2 min-w-0 @[820px]:w-72">
              <SearchInput
                label="搜索任务"
                placeholder="搜索任务"
                title="搜索任务、博主、直播标题或编号"
                value={search}
                onChange={setSearch}
                maxLength={200}
              />
            </div>
          </div>
        </div>
        {tasksQuery.isPending ? (
          <>
            <TaskColumns />
            <RowSkeletons
              label="正在加载任务"
              layout="tasks"
              rows={5}
              className="border-t border-border"
            />
          </>
        ) : tasksQuery.error && (!tasksQuery.data || forbidden) ? (
          forbidden ? (
            <ForbiddenState description={problemText(tasksQuery.error)} />
          ) : (
            <ErrorState
              title="任务列表加载失败"
              description={problemText(tasksQuery.error)}
              onRetry={() => void tasksQuery.refetch()}
              retrying={tasksQuery.isFetching}
            />
          )
        ) : (
          <>
            <RefreshWarning query={tasksQuery} label="任务" />
            {stateGroup === "failed" && (
              <p className="px-4 py-2 text-xs text-secondary">
                {unrecovered
                  ? "当前只列出尚未被后续成功覆盖的失败。"
                  : "失败列表包含历史失败。同一对象若已有后续成功，直播详情只统计尚未恢复的失败。"}
              </p>
            )}
            <div className="divide-y divide-border border-t border-border">
              <TaskRows
                sections={sections}
                collapsed={collapsed}
                toggle={toggle}
                liveSessionId={liveSessionId}
              />
              {!matches.length && !filtered ? (
                <EmptyState
                  title="暂无任务记录"
                  description="创建任务后，可在这里查看执行进度和结果。"
                />
              ) : (
                !matches.length && (
                  <div className="grid justify-items-center gap-3 px-4 py-14 text-center text-sm">
                    <h3 className="font-medium">
                      {query ? "没有匹配的任务" : "当前筛选下没有任务"}
                    </h3>
                    {liveSessionId && sequence !== null && (
                      <Button
                        size="compact"
                        variant="primary"
                        onClick={() => clearFilters("whole-session")}
                      >
                        查看本场全部任务
                      </Button>
                    )}
                    {ordinaryFilters && (
                      <Button size="compact" onClick={() => clearFilters("ordinary")}>
                        清除筛选
                      </Button>
                    )}
                  </div>
                )
              )}
            </div>
            {search.trim() === serverQuery && <Pagination sticky {...pagination.controls} />}
          </>
        )}
      </section>
    </div>
  );
}

function TaskDetailPage({ taskId }: { taskId: string }) {
  const [detailParams] = useSearchParams();
  const taskQuery = useQuery({
    queryKey: queryKeys.task(taskId),
    queryFn: ({ signal }) => getTask(taskId, signal),
  });
  const [moreOpen, setMoreOpen] = useState(false);
  const reviewReturn = useReviewReturn(
    detailParams,
    taskQuery.data?.id === taskId ? taskQuery.data : undefined,
  );
  if (
    !taskQuery.data ||
    (isProblemError(taskQuery.error) &&
      (taskQuery.error.status === 404 || taskQuery.error.forbidden))
  ) {
    if (isProblemError(taskQuery.error) && taskQuery.error.status === 404) {
      return <DetailNotFound backTo="/tasks" />;
    }
    return (
      <div className="@container space-y-5">
        {taskQuery.isPending ? (
          <DetailSkeleton layout="task" label="正在加载任务详情" />
        ) : (
          <ErrorState
            title="任务详情加载失败"
            description={problemText(taskQuery.error)}
            onRetry={() => void taskQuery.refetch()}
            retrying={taskQuery.isFetching}
          />
        )}
      </div>
    );
  }

  const task = taskQuery.data;
  const terminal = terminalTaskStates.includes(task.state);
  const session = visibleSession(task);
  const review = isPromptReviewKind(task.kind);
  const liveTitle = task.context?.content_title || (task.content_id ? "关联内容名称未获取" : null);
  const heading = review ? taskKindTitle(task) : liveTitle || taskKindTitle(task);
  const creatorName = task.context?.creator_name;
  const reviewSource = review
    ? promptReviewSourceLabel(task.kind, task.context?.content_title, creatorName)
    : null;
  const liveTarget = liveResultTarget(task);
  const returnSession =
    detailParams.get("from") === "live"
      ? readSessionFilter(detailParams.get("live_session_id"))
      : null;
  return (
    <Dialog open={moreOpen} onOpenChange={setMoreOpen}>
      <div
        className="@container relative space-y-3 [&_h1]:@max-[20rem]:text-base"
        data-testid="task-detail-page"
      >
        <DetailPageHeader
          actions={
            <>
              {reviewReturn && !reviewReturn.unavailable && (
                <Button asChild size="compact" variant="secondary">
                  <Link to={reviewReturn.path}>
                    <ArrowLeft aria-hidden />
                    返回评测历史
                  </Link>
                </Button>
              )}
              {returnSession && returnSession === session && (
                <Button asChild size="compact" variant="secondary">
                  <Link to={`/live/${returnSession}`}>
                    <ArrowLeft aria-hidden />
                    返回直播
                  </Link>
                </Button>
              )}
              <TaskMoreDetailsButton />
            </>
          }
          title={
            session && !review && !liveTarget ? (
              <Link
                className="group/live inline-flex max-w-full items-center gap-1.5 rounded-sm text-accent underline decoration-accent/40 decoration-1 underline-offset-4 transition-colors hover:text-accent-hover hover:decoration-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                to={`/live/${session}`}
                title="打开对应直播详情"
              >
                <span className="truncate">{heading}</span>
                <ArrowUpRight
                  aria-hidden
                  className="size-[1.05em] shrink-0 transition-transform group-hover/live:-translate-y-0.5 group-hover/live:translate-x-0.5"
                />
              </Link>
            ) : (
              heading
            )
          }
          avatar={
            <TaskIcon kind={task.kind} stage={task.stage} platform={task.context?.platform} large />
          }
          showAvatarOnMobile
          status={
            <>
              <TaskStatusBadge state={task.state} control={terminal ? "none" : task.control} />
              <TaskIdentifier id={task.id} />
              {task.context?.simulated === true && (
                <Badge className="border-warning/35 text-warning">模拟结果</Badge>
              )}
            </>
          }
        >
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            {reviewReturn?.unavailable && (
              <span role="status" className="text-warning">
                原评测记录或版本暂不可用，已保留任务详情。
              </span>
            )}
            {review && task.context?.review_detail && (
              <span className="truncate text-secondary">
                {task.context.review_detail.mode === "provider" ? "真实模型评测" : "离线回放评测"}
              </span>
            )}
            {reviewSource && (
              <span className="min-w-0 truncate" title={reviewSource}>
                {reviewSource}
              </span>
            )}
            {!review && creatorName && (
              <span className="truncate" title={creatorName}>
                {creatorName}
              </span>
            )}
            {!review && liveTitle && (
              <span className="truncate" title={task.kind}>
                {taskKindTitle(task)}
              </span>
            )}
            {!review && task.context?.scope && (
              <span className="min-w-0 tabular-nums">{task.context.scope}</span>
            )}
            {review && session && task.context?.content_title && (
              <Link
                className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
                to={`/live/${session}`}
                title="查看评测使用的样本直播"
              >
                查看样本直播
                <ArrowUpRight aria-hidden className="size-3.5" />
              </Link>
            )}
            {!review && liveTarget && session && (
              <Link
                className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
                to={`/live/${session}`}
                state={{
                  taskSession: session,
                  taskStart: task.context?.playback_start_ms,
                  taskSequence: task.context?.sequence ?? undefined,
                  livePanel: liveTarget.panel,
                }}
              >
                <SquarePlay className="size-3.5" aria-hidden />
                {liveTarget.label}
              </Link>
            )}
          </div>
        </DetailPageHeader>
        <RefreshWarning query={taskQuery} label="任务详情" />
        <div className="relative">
          <RefreshLine active={taskQuery.isRefetching} />
          <TaskPanels task={task} />
        </div>
      </div>
    </Dialog>
  );
}
